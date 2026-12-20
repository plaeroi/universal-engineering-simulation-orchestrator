"""SQLite persistence layer for UESO v0.2.0 with migrations, leases, fencing, and recovery."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, TypeVar

from ueso.contracts import (
    CONTRACT_SCHEMA_VERSION,
    ArtifactManifest,
    ComputeReservationRecord,
    FencingToken,
    HeartbeatRecord,
    IntegrationJournalRecord,
    LeasePolicy,
    LeaseToken,
    OwnershipStatus,
    ProcessIdentity,
    ProvenanceRecord,
    RecoveryClassification,
    RecoveryDecision,
    RecoveryEvidence,
    ReservationState,
    RunAttempt,
    RunError,
    RunEvent,
    RunLease,
    RunResources,
    RunStatus,
    SimulationInput,
    SimulationRun,
    SimulationRunSpec,
    WorkerCapability,
    WorkerIdentity,
    WorkerSession,
    utc_now_iso,
)
from ueso.errors import (
    ConcurrencyError,
    IdempotencyConflictError,
    LeaseExpiredError,
    MigrationError,
    OwnershipConflictError,
    PersistenceError,
    RunNotFoundError,
    StaleFencingTokenError,
    WorkerUnavailableError,
)
from ueso.lifecycle import ACTIVE_STATUSES, TERMINAL_STATUSES, assert_valid_transition
from ueso.security import JsonValue, parse_strict_json

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

_T = TypeVar("_T")

DB_SCHEMA_VERSION = 5

_V1_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    schema_version TEXT NOT NULL,
    spec_json TEXT NOT NULL,
    spec_digest TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    current_attempt INTEGER NOT NULL,
    workspace_path TEXT NOT NULL,
    owner_token TEXT,
    cancellation_requested INTEGER NOT NULL DEFAULT 0,
    last_error_json TEXT,
    synthetic INTEGER NOT NULL DEFAULT 0,
    fencing_epoch INTEGER NOT NULL DEFAULT 0,
    reconciliation_required INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS attempts (
    attempt_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    attempt_number INTEGER NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    exit_code INTEGER,
    worker_pid INTEGER,
    owner_token TEXT,
    error_json TEXT,
    synthetic INTEGER NOT NULL DEFAULT 0,
    fencing_epoch INTEGER NOT NULL DEFAULT 0,
    worker_session_id TEXT,
    process_identity_json TEXT,
    UNIQUE(run_id, attempt_number)
);

CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    sequence_number INTEGER NOT NULL,
    from_status TEXT,
    to_status TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    attempt_number INTEGER,
    reason TEXT NOT NULL,
    actor TEXT NOT NULL,
    UNIQUE(run_id, sequence_number)
);

CREATE TABLE IF NOT EXISTS artifacts (
    artifact_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    attempt_number INTEGER NOT NULL,
    adapter_name TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    artifact_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    collected_at TEXT NOT NULL,
    synthetic INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS provenance (
    provenance_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    attempt_number INTEGER NOT NULL,
    record_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(run_id, attempt_number)
);
"""

_V2_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL,
    description TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS worker_sessions (
    session_id TEXT PRIMARY KEY,
    worker_id TEXT NOT NULL,
    pid INTEGER NOT NULL,
    hostname TEXT NOT NULL,
    started_at TEXT NOT NULL,
    last_heartbeat_at TEXT NOT NULL,
    capabilities_json TEXT NOT NULL,
    status TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS run_leases (
    lease_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    attempt_id TEXT,
    worker_id TEXT NOT NULL,
    worker_session_id TEXT NOT NULL REFERENCES worker_sessions(session_id),
    fencing_epoch INTEGER NOT NULL,
    acquired_at TEXT NOT NULL,
    acquired_at_epoch REAL NOT NULL,
    expires_at TEXT NOT NULL,
    expires_at_epoch REAL NOT NULL,
    last_heartbeat_at TEXT NOT NULL,
    last_heartbeat_epoch REAL NOT NULL,
    status TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    UNIQUE(run_id, fencing_epoch)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_active_lease_per_run
    ON run_leases(run_id) WHERE status = 'ACTIVE';

CREATE TABLE IF NOT EXISTS idempotency_keys (
    idempotency_key TEXT PRIMARY KEY,
    operation TEXT NOT NULL,
    run_id TEXT NOT NULL,
    request_digest TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS recovery_decisions (
    decision_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    classification TEXT NOT NULL,
    action_taken TEXT NOT NULL,
    safe_to_retry INTEGER NOT NULL,
    reason TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    decided_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS system_metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS plugin_manifests (
    plugin_id TEXT NOT NULL,
    plugin_version TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    trust_level TEXT NOT NULL,
    registry_state TEXT NOT NULL,
    registered_at TEXT NOT NULL,
    PRIMARY KEY (plugin_id, plugin_version)
);

CREATE TABLE IF NOT EXISTS plugin_authorizations (
    plugin_id TEXT PRIMARY KEY,
    auth_json TEXT NOT NULL,
    authorized_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS run_plugin_bindings (
    run_id TEXT PRIMARY KEY REFERENCES runs(run_id) ON DELETE CASCADE,
    plugin_id TEXT NOT NULL,
    plugin_version TEXT NOT NULL,
    failure_category TEXT,
    bound_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS compute_reservations (
    reservation_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    attempt_number INTEGER NOT NULL,
    assignment_id TEXT,
    worker_id TEXT NOT NULL,
    cpu_cores INTEGER NOT NULL,
    memory_mb INTEGER NOT NULL,
    scratch_mb INTEGER NOT NULL,
    owner_session_id TEXT NOT NULL,
    fencing_epoch INTEGER NOT NULL,
    state TEXT NOT NULL,
    release_outcome TEXT,
    failure_classification TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_reconciled_at TEXT,
    UNIQUE(run_id, attempt_number, fencing_epoch)
);

CREATE TABLE IF NOT EXISTS integration_journal (
    journal_id TEXT PRIMARY KEY,
    correlation_id TEXT NOT NULL,
    sequence_number INTEGER NOT NULL,
    schema_version TEXT NOT NULL,
    stage TEXT NOT NULL,
    component TEXT NOT NULL,
    run_id TEXT NOT NULL,
    attempt_number INTEGER NOT NULL,
    outcome TEXT NOT NULL,
    error_code TEXT,
    duration_ms REAL NOT NULL,
    recorded_at TEXT NOT NULL,
    UNIQUE(correlation_id, sequence_number)
);

CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status);
CREATE INDEX IF NOT EXISTS idx_events_run_seq ON events(run_id, sequence_number);
CREATE INDEX IF NOT EXISTS idx_attempts_run ON attempts(run_id, attempt_number);
CREATE INDEX IF NOT EXISTS idx_artifacts_run ON artifacts(run_id, attempt_number);
CREATE INDEX IF NOT EXISTS idx_leases_run ON run_leases(run_id, fencing_epoch);
CREATE INDEX IF NOT EXISTS idx_reservations_state ON compute_reservations(state);
CREATE INDEX IF NOT EXISTS idx_reservations_run ON compute_reservations(run_id, attempt_number);
CREATE INDEX IF NOT EXISTS idx_journal_run ON integration_journal(run_id, sequence_number);
"""

_REQUIRED_TABLES = frozenset(
    {
        "schema_migrations",
        "runs",
        "attempts",
        "events",
        "artifacts",
        "provenance",
        "worker_sessions",
        "run_leases",
        "idempotency_keys",
        "recovery_decisions",
        "system_metadata",
        "plugin_manifests",
        "plugin_authorizations",
        "run_plugin_bindings",
        "compute_reservations",
        "integration_journal",
    }
)


def _exec_ddl(conn: sqlite3.Connection, sql_script: str) -> None:
    """Execute DDL statements individually without implicit executescript COMMIT."""
    for raw_stmt in sql_script.split(";"):
        stmt = raw_stmt.strip()
        if stmt:
            conn.execute(stmt)


def _epoch_to_iso(epoch_seconds: float) -> str:
    return datetime.fromtimestamp(epoch_seconds, tz=UTC).isoformat().replace("+00:00", "Z")


def _sqlite_now_epoch(conn: sqlite3.Connection) -> float:
    row = conn.execute("SELECT (julianday('now') - 2440587.5) * 86400.0 AS now_s").fetchone()
    return float(row["now_s"])


def _check_and_advance_clock_watermark(conn: sqlite3.Connection, now_s: float) -> None:
    """Detect backward system clock jumps across process restarts using durable SQLite watermark."""
    row = conn.execute(
        "SELECT value FROM system_metadata WHERE key = 'last_observed_utc_epoch'"
    ).fetchone()
    if row is not None:
        last_s = float(row["value"])
        if now_s < last_s - 5.0:
            raise LeaseExpiredError(
                f"Backward system clock jump detected relative to durable watermark "
                f"({now_s:.3f} < {last_s:.3f})"
            )
    if row is None or now_s > float(row["value"]):
        conn.execute(
            """
            INSERT INTO system_metadata (key, value, updated_at)
            VALUES ('last_observed_utc_epoch', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (f"{now_s:.6f}", _epoch_to_iso(now_s)),
        )


class RunStore:
    """Transactional SQLite store for UESO state, leases, fencing, and recovery."""

    def __init__(
        self,
        db_path: Path,
        *,
        max_busy_retries: int = 10,
        busy_retry_delay_seconds: float = 0.02,
    ) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._max_busy_retries = max_busy_retries
        self._busy_retry_delay_seconds = busy_retry_delay_seconds
        self._init_and_migrate()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = sqlite3.connect(
                str(self.db_path),
                timeout=5.0,
                isolation_level=None,  # Explicit BEGIN IMMEDIATE / COMMIT / ROLLBACK
                check_same_thread=False,
            )
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA foreign_keys = ON")
                conn.execute("PRAGMA journal_mode = WAL")
                conn.execute("PRAGMA synchronous = FULL")
                conn.execute("PRAGMA busy_timeout = 5000")
                yield conn
            except sqlite3.DatabaseError as exc:
                msg = str(exc).lower()
                if "malformed" in msg or "corrupt" in msg or "not a database" in msg:
                    raise MigrationError(f"Database corruption detected: {exc}") from exc
                raise PersistenceError(f"SQLite error: {exc}") from exc
            finally:
                conn.close()

    def _run_write_tx(self, fn: Callable[[sqlite3.Connection], _T]) -> _T:
        """Execute fn inside a BEGIN IMMEDIATE transaction with bounded busy retries."""
        last_exc: sqlite3.OperationalError | None = None
        for attempt in range(self._max_busy_retries + 1):
            try:
                with self._connect() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        result = fn(conn)
                        conn.execute("COMMIT")
                        return result
                    except Exception:
                        with contextlib.suppress(sqlite3.Error):
                            conn.execute("ROLLBACK")
                        raise
            except PersistenceError as exc:
                cause = exc.__cause__
                if isinstance(cause, sqlite3.OperationalError) and (
                    "locked" in str(cause).lower() or "busy" in str(cause).lower()
                ):
                    last_exc = cause
                    if attempt < self._max_busy_retries:
                        time.sleep(self._busy_retry_delay_seconds)
                        continue
                raise
        raise PersistenceError(
            f"SQLite write contention exceeded {self._max_busy_retries} retries: {last_exc}"
        )

    def _init_and_migrate(self) -> None:
        def _migrate(conn: sqlite3.Connection) -> None:
            tables = {
                str(r["name"])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "schema_migrations" not in tables:
                if "runs" not in tables:
                    # Fresh v0.2.0 database
                    _exec_ddl(conn, _V1_TABLES_SQL + _V2_TABLES_SQL)
                    now = utc_now_iso()
                    mig_sql = (
                        "INSERT INTO schema_migrations (version, applied_at, description) "
                        "VALUES (?, ?, ?)"
                    )
                    conn.execute(mig_sql, (1, now, "UESO v0.1.0 baseline schema"))
                    conn.execute(
                        mig_sql,
                        (2, now, "UESO v0.2.0 cross-process leases, fencing, and recovery"),
                    )
                    conn.execute(
                        mig_sql,
                        (3, now, "UESO v0.2.1 durable clock watermark and system metadata"),
                    )
                    conn.execute(
                        mig_sql,
                        (4, now, "UESO v0.3.0 plugin manifests, authorizations, and bindings"),
                    )
                    conn.execute(
                        mig_sql,
                        (
                            5,
                            now,
                            "UESO v0.3.4 durable compute reservations and integration journal",
                        ),
                    )
                else:
                    # Legacy v0.1.0 database -> migrate to v5
                    self._apply_v1_to_v2_migration(conn)
                    self._apply_v2_to_v3_migration(conn)
                    self._apply_v3_to_v4_migration(conn)
                    self._apply_v4_to_v5_migration(conn)
            else:
                row = conn.execute(
                    "SELECT MAX(version) AS max_ver FROM schema_migrations"
                ).fetchone()
                max_ver = row["max_ver"] if row is not None else None
                if max_ver is None or int(max_ver) < 1:
                    raise MigrationError("Corrupted schema_migrations table: no valid version")
                ver = int(max_ver)
                if ver > DB_SCHEMA_VERSION:
                    raise MigrationError(
                        f"Unsupported future database schema version {ver} "
                        f"(supported: {DB_SCHEMA_VERSION})"
                    )
                if ver == 1:
                    self._apply_v1_to_v2_migration(conn)
                    self._apply_v2_to_v3_migration(conn)
                    self._apply_v3_to_v4_migration(conn)
                    self._apply_v4_to_v5_migration(conn)
                elif ver == 2:
                    self._apply_v2_to_v3_migration(conn)
                    self._apply_v3_to_v4_migration(conn)
                    self._apply_v4_to_v5_migration(conn)
                elif ver == 3:
                    self._apply_v3_to_v4_migration(conn)
                    self._apply_v4_to_v5_migration(conn)
                elif ver == 4:
                    self._apply_v4_to_v5_migration(conn)

            # Verify schema integrity
            final_tables = {
                str(r["name"])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            missing = _REQUIRED_TABLES - final_tables
            if missing:
                raise MigrationError(
                    f"Corrupted database schema; missing required tables: {sorted(missing)}"
                )

        self._run_write_tx(_migrate)

    @staticmethod
    def _apply_v1_to_v2_migration(conn: sqlite3.Connection) -> None:
        run_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(runs)").fetchall()}
        if "fencing_epoch" not in run_cols:
            conn.execute("ALTER TABLE runs ADD COLUMN fencing_epoch INTEGER NOT NULL DEFAULT 0")
        if "reconciliation_required" not in run_cols:
            conn.execute(
                "ALTER TABLE runs ADD COLUMN reconciliation_required INTEGER NOT NULL DEFAULT 0"
            )

        att_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(attempts)").fetchall()}
        if "fencing_epoch" not in att_cols:
            conn.execute("ALTER TABLE attempts ADD COLUMN fencing_epoch INTEGER NOT NULL DEFAULT 0")
        if "worker_session_id" not in att_cols:
            conn.execute("ALTER TABLE attempts ADD COLUMN worker_session_id TEXT")
        if "process_identity_json" not in att_cols:
            conn.execute("ALTER TABLE attempts ADD COLUMN process_identity_json TEXT")

        _exec_ddl(conn, _V2_TABLES_SQL)
        now = utc_now_iso()
        mig_sql = (
            "INSERT OR IGNORE INTO schema_migrations (version, applied_at, description) "
            "VALUES (?, ?, ?)"
        )
        conn.execute(mig_sql, (1, now, "UESO v0.1.0 baseline schema (migrated)"))
        conn.execute(
            mig_sql,
            (2, now, "UESO v0.2.0 cross-process leases, fencing, and recovery"),
        )

    @staticmethod
    def _apply_v2_to_v3_migration(conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS system_metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        now = utc_now_iso()
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (version, applied_at, description) "
            "VALUES (?, ?, ?)",
            (3, now, "UESO v0.2.1 durable clock watermark and system metadata"),
        )

    @staticmethod
    def _apply_v3_to_v4_migration(conn: sqlite3.Connection) -> None:
        _exec_ddl(
            conn,
            """
            CREATE TABLE IF NOT EXISTS plugin_manifests (
                plugin_id TEXT NOT NULL,
                plugin_version TEXT NOT NULL,
                manifest_json TEXT NOT NULL,
                trust_level TEXT NOT NULL,
                registry_state TEXT NOT NULL,
                registered_at TEXT NOT NULL,
                PRIMARY KEY (plugin_id, plugin_version)
            );
            CREATE TABLE IF NOT EXISTS plugin_authorizations (
                plugin_id TEXT PRIMARY KEY,
                auth_json TEXT NOT NULL,
                authorized_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS run_plugin_bindings (
                run_id TEXT PRIMARY KEY REFERENCES runs(run_id) ON DELETE CASCADE,
                plugin_id TEXT NOT NULL,
                plugin_version TEXT NOT NULL,
                failure_category TEXT,
                bound_at TEXT NOT NULL
            );
            """,
        )
        now = utc_now_iso()
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (version, applied_at, description) "
            "VALUES (?, ?, ?)",
            (4, now, "UESO v0.3.0 plugin manifests, authorizations, and bindings"),
        )

    @staticmethod
    def _apply_v4_to_v5_migration(conn: sqlite3.Connection) -> None:
        _exec_ddl(
            conn,
            """
            CREATE TABLE IF NOT EXISTS compute_reservations (
                reservation_id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                attempt_number INTEGER NOT NULL,
                assignment_id TEXT,
                worker_id TEXT NOT NULL,
                cpu_cores INTEGER NOT NULL,
                memory_mb INTEGER NOT NULL,
                scratch_mb INTEGER NOT NULL,
                owner_session_id TEXT NOT NULL,
                fencing_epoch INTEGER NOT NULL,
                state TEXT NOT NULL,
                release_outcome TEXT,
                failure_classification TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_reconciled_at TEXT,
                UNIQUE(run_id, attempt_number, fencing_epoch)
            );
            CREATE TABLE IF NOT EXISTS integration_journal (
                journal_id TEXT PRIMARY KEY,
                correlation_id TEXT NOT NULL,
                sequence_number INTEGER NOT NULL,
                schema_version TEXT NOT NULL,
                stage TEXT NOT NULL,
                component TEXT NOT NULL,
                run_id TEXT NOT NULL,
                attempt_number INTEGER NOT NULL,
                outcome TEXT NOT NULL,
                error_code TEXT,
                duration_ms REAL NOT NULL,
                recorded_at TEXT NOT NULL,
                UNIQUE(correlation_id, sequence_number)
            );
            CREATE INDEX IF NOT EXISTS idx_reservations_state ON compute_reservations(state);
            CREATE INDEX IF NOT EXISTS idx_reservations_run
                ON compute_reservations(run_id, attempt_number);
            CREATE INDEX IF NOT EXISTS idx_journal_run
                ON integration_journal(run_id, sequence_number);
            """,
        )
        now = utc_now_iso()
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (version, applied_at, description) "
            "VALUES (?, ?, ?)",
            (5, now, "UESO v0.3.4 durable compute reservations and integration journal"),
        )

    def get_schema_version(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()
            if row is None or row["v"] is None:
                raise MigrationError("Missing schema version")
            return int(row["v"])

    # ------------------------------------------------------------------
    # Worker Sessions
    # ------------------------------------------------------------------

    def register_worker(self, identity: WorkerIdentity) -> WorkerSession:
        session_id = f"sess_{uuid.uuid4().hex[:16]}"
        now = utc_now_iso()
        caps_json = json.dumps([c.value for c in identity.capabilities])

        def _tx(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                INSERT INTO worker_sessions (
                    session_id, worker_id, pid, hostname, started_at,
                    last_heartbeat_at, capabilities_json, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    identity.worker_id,
                    identity.pid,
                    identity.hostname,
                    identity.started_at,
                    now,
                    caps_json,
                    "ACTIVE",
                ),
            )

        self._run_write_tx(_tx)
        return self.get_worker_session(session_id)

    def get_worker_session(self, session_id: str) -> WorkerSession:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM worker_sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
            if row is None:
                raise WorkerUnavailableError(f"Worker session not found: {session_id}")
            return self._row_to_worker_session(row)

    def list_worker_sessions(self, *, active_only: bool = False) -> list[WorkerSession]:
        with self._connect() as conn:
            if active_only:
                rows = conn.execute(
                    "SELECT * FROM worker_sessions WHERE status = 'ACTIVE' ORDER BY started_at DESC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM worker_sessions ORDER BY started_at DESC"
                ).fetchall()
            return [self._row_to_worker_session(r) for r in rows]

    def revoke_worker_session(self, session_id: str) -> None:
        def _tx(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE worker_sessions SET status = 'REVOKED' WHERE session_id = ?",
                (session_id,),
            )

        self._run_write_tx(_tx)

    # ------------------------------------------------------------------
    # Leases & Fencing
    # ------------------------------------------------------------------

    @staticmethod
    def _check_scheduler_hold(conn: sqlite3.Connection, run_id: str) -> None:
        pending = conn.execute(
            "SELECT 1 FROM compute_reservations WHERE run_id = ? AND state = ? LIMIT 1",
            (run_id, ReservationState.RECONCILIATION_REQUIRED.value),
        ).fetchone()
        if pending:
            raise OwnershipConflictError(
                f"Run {run_id!r} requires scheduler reconciliation before execution"
            )

    def acquire_run_lease(
        self,
        run_id: str,
        worker_session_id: str,
        *,
        lease_policy: LeasePolicy | None = None,
        attempt_id: str | None = None,
    ) -> LeaseToken:
        policy = lease_policy or LeasePolicy()
        lease_id = f"lease_{uuid.uuid4().hex[:16]}"

        def _tx(conn: sqlite3.Connection) -> LeaseToken:
            sess = conn.execute(
                "SELECT * FROM worker_sessions WHERE session_id = ?",
                (worker_session_id,),
            ).fetchone()
            if sess is None or sess["status"] != "ACTIVE":
                raise WorkerUnavailableError(
                    f"Worker session {worker_session_id!r} is missing or not ACTIVE"
                )

            run_row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if run_row is None:
                raise RunNotFoundError(run_id)
            self._check_scheduler_hold(conn, run_id)
            run_status = RunStatus(run_row["status"])
            if int(run_row["reconciliation_required"]) == 1:
                raise OwnershipConflictError(
                    f"Run {run_id!r} requires manual reconciliation before lease acquisition"
                )
            if run_status != RunStatus.READY:
                raise OwnershipConflictError(
                    f"Run {run_id!r} cannot acquire lease from status {run_status.value}"
                )

            now_s = _sqlite_now_epoch(conn)
            _check_and_advance_clock_watermark(conn, now_s)
            active_lease = conn.execute(
                "SELECT * FROM run_leases WHERE run_id = ? AND status = 'ACTIVE'",
                (run_id,),
            ).fetchone()
            if active_lease is not None:
                exp_s = float(active_lease["expires_at_epoch"])
                last_hb_s = float(active_lease["last_heartbeat_epoch"])
                if now_s < last_hb_s - 5.0:
                    raise LeaseExpiredError(
                        "Backward system clock jump detected during lease check"
                    )
                if exp_s > now_s:
                    raise OwnershipConflictError(
                        f"Run {run_id!r} already has active lease {active_lease['lease_id']!r} "
                        f"owned by session {active_lease['worker_session_id']!r}"
                    )
                # Lease is expired; supersede it before creating new epoch
                conn.execute(
                    "UPDATE run_leases SET status = 'EXPIRED' WHERE lease_id = ?",
                    (active_lease["lease_id"],),
                )

            max_epoch_row = conn.execute(
                """
                SELECT MAX(e) AS max_e FROM (
                    SELECT fencing_epoch AS e FROM runs WHERE run_id = ?
                    UNION ALL
                    SELECT COALESCE(MAX(fencing_epoch), 0) AS e FROM run_leases WHERE run_id = ?
                )
                """,
                (run_id, run_id),
            ).fetchone()
            new_epoch = int(max_epoch_row["max_e"]) + 1
            expires_s = now_s + policy.lease_duration_seconds
            now_iso = _epoch_to_iso(now_s)
            expires_iso = _epoch_to_iso(expires_s)

            conn.execute(
                """
                INSERT INTO run_leases (
                    lease_id, run_id, attempt_id, worker_id, worker_session_id,
                    fencing_epoch, acquired_at, acquired_at_epoch,
                    expires_at, expires_at_epoch, last_heartbeat_at, last_heartbeat_epoch,
                    status, schema_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lease_id,
                    run_id,
                    attempt_id,
                    sess["worker_id"],
                    worker_session_id,
                    new_epoch,
                    now_iso,
                    now_s,
                    expires_iso,
                    expires_s,
                    now_iso,
                    now_s,
                    OwnershipStatus.ACTIVE.value,
                    CONTRACT_SCHEMA_VERSION,
                ),
            )
            owner_str = f"{worker_session_id}:{new_epoch}"
            conn.execute(
                """
                UPDATE runs
                SET fencing_epoch = ?, owner_token = ?, updated_at = ?
                WHERE run_id = ?
                """,
                (new_epoch, owner_str, now_iso, run_id),
            )
            return LeaseToken(
                lease_id=lease_id,
                run_id=run_id,
                attempt_id=attempt_id,
                worker_id=str(sess["worker_id"]),
                worker_session_id=worker_session_id,
                fencing_epoch=new_epoch,
            )

        return self._run_write_tx(_tx)

    def renew_run_lease(
        self,
        token: LeaseToken,
        *,
        lease_policy: LeasePolicy | None = None,
    ) -> HeartbeatRecord:
        policy = lease_policy or LeasePolicy()
        hb_id = f"hb_{uuid.uuid4().hex[:16]}"

        def _tx(conn: sqlite3.Connection) -> HeartbeatRecord:
            sess = conn.execute(
                "SELECT status FROM worker_sessions WHERE session_id = ?",
                (token.worker_session_id,),
            ).fetchone()
            if sess is None or sess["status"] != "ACTIVE":
                raise StaleFencingTokenError(
                    f"Worker session {token.worker_session_id!r} is no longer ACTIVE"
                )

            lease = conn.execute(
                "SELECT * FROM run_leases WHERE lease_id = ? AND run_id = ?",
                (token.lease_id, token.run_id),
            ).fetchone()
            if lease is None:
                raise StaleFencingTokenError(f"Lease {token.lease_id!r} not found")
            if lease["status"] != OwnershipStatus.ACTIVE.value:
                raise LeaseExpiredError(
                    f"Lease {token.lease_id!r} is {lease['status']} and cannot be renewed"
                )
            if (
                lease["worker_session_id"] != token.worker_session_id
                or int(lease["fencing_epoch"]) != token.fencing_epoch
            ):
                raise StaleFencingTokenError("Lease session or fencing epoch mismatch")

            run_row = conn.execute(
                "SELECT fencing_epoch FROM runs WHERE run_id = ?", (token.run_id,)
            ).fetchone()
            if run_row is None or int(run_row["fencing_epoch"]) != token.fencing_epoch:
                raise StaleFencingTokenError("Run fencing epoch superseded")

            now_s = _sqlite_now_epoch(conn)
            _check_and_advance_clock_watermark(conn, now_s)
            last_hb_s = float(lease["last_heartbeat_epoch"])
            exp_s = float(lease["expires_at_epoch"])
            if now_s < last_hb_s - 5.0:
                conn.execute(
                    "UPDATE run_leases SET status = ? WHERE lease_id = ?",
                    (OwnershipStatus.EXPIRED.value, token.lease_id),
                )
                raise LeaseExpiredError("Backward system clock jump detected; lease invalidated")
            if exp_s <= now_s:
                conn.execute(
                    "UPDATE run_leases SET status = ? WHERE lease_id = ?",
                    (OwnershipStatus.EXPIRED.value, token.lease_id),
                )
                raise LeaseExpiredError(f"Lease {token.lease_id!r} already expired")

            new_exp_s = now_s + policy.lease_duration_seconds
            now_iso = _epoch_to_iso(now_s)
            exp_iso = _epoch_to_iso(new_exp_s)
            conn.execute(
                """
                UPDATE run_leases
                SET expires_at = ?, expires_at_epoch = ?,
                    last_heartbeat_at = ?, last_heartbeat_epoch = ?
                WHERE lease_id = ? AND status = 'ACTIVE' AND fencing_epoch = ?
                """,
                (exp_iso, new_exp_s, now_iso, now_s, token.lease_id, token.fencing_epoch),
            )
            conn.execute(
                "UPDATE worker_sessions SET last_heartbeat_at = ? WHERE session_id = ?",
                (now_iso, token.worker_session_id),
            )
            return HeartbeatRecord(
                heartbeat_id=hb_id,
                lease_id=token.lease_id,
                run_id=token.run_id,
                worker_session_id=token.worker_session_id,
                fencing_epoch=token.fencing_epoch,
                recorded_at=now_iso,
                expires_at=exp_iso,
                status=OwnershipStatus.ACTIVE,
            )

        return self._run_write_tx(_tx)

    def release_run_lease(self, token: LeaseToken) -> None:
        def _tx(conn: sqlite3.Connection) -> None:
            lease = conn.execute(
                "SELECT * FROM run_leases WHERE lease_id = ? AND run_id = ?",
                (token.lease_id, token.run_id),
            ).fetchone()
            if lease is None:
                raise StaleFencingTokenError(f"Lease {token.lease_id!r} not found")
            if (
                lease["worker_session_id"] != token.worker_session_id
                or int(lease["fencing_epoch"]) != token.fencing_epoch
            ):
                raise StaleFencingTokenError("Cannot release lease with stale fencing token")
            if lease["status"] == OwnershipStatus.ACTIVE.value:
                conn.execute(
                    "UPDATE run_leases SET status = ? WHERE lease_id = ?",
                    (OwnershipStatus.RELEASED.value, token.lease_id),
                )
            now = utc_now_iso()
            conn.execute(
                "UPDATE runs SET owner_token = NULL, updated_at = ? "
                "WHERE run_id = ? AND fencing_epoch = ?",
                (now, token.run_id, token.fencing_epoch),
            )

        self._run_write_tx(_tx)

    def get_run_lease(self, run_id: str) -> RunLease | None:
        with self._connect() as conn:
            exists = conn.execute("SELECT 1 FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if exists is None:
                raise RunNotFoundError(run_id)
            row = conn.execute(
                "SELECT * FROM run_leases WHERE run_id = ? ORDER BY fencing_epoch DESC LIMIT 1",
                (run_id,),
            ).fetchone()
            return self._row_to_lease(row) if row is not None else None

    def _assert_valid_fence(
        self, conn: sqlite3.Connection, run_id: str, fencing_token: FencingToken
    ) -> None:
        if fencing_token.run_id != run_id:
            raise StaleFencingTokenError("FencingToken run_id mismatch")
        lease = conn.execute(
            "SELECT * FROM run_leases WHERE lease_id = ? AND run_id = ?",
            (fencing_token.lease_id, run_id),
        ).fetchone()
        if lease is None:
            raise StaleFencingTokenError(f"Lease {fencing_token.lease_id!r} not found")
        if lease["status"] != OwnershipStatus.ACTIVE.value:
            raise StaleFencingTokenError(
                f"Lease {fencing_token.lease_id!r} is not ACTIVE (status={lease['status']})"
            )
        if (
            lease["worker_session_id"] != fencing_token.worker_session_id
            or int(lease["fencing_epoch"]) != fencing_token.fencing_epoch
        ):
            raise StaleFencingTokenError("Stale worker session or fencing epoch")
        run_row = conn.execute(
            "SELECT fencing_epoch FROM runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        if run_row is None or int(run_row["fencing_epoch"]) != fencing_token.fencing_epoch:
            raise StaleFencingTokenError("Run fencing epoch superseded")
        now_s = _sqlite_now_epoch(conn)
        if float(lease["expires_at_epoch"]) <= now_s:
            conn.execute(
                "UPDATE run_leases SET status = ? WHERE lease_id = ?",
                (OwnershipStatus.EXPIRED.value, fencing_token.lease_id),
            )
            raise LeaseExpiredError(f"Lease {fencing_token.lease_id!r} expired")

    def expire_lease_for_test(self, lease_id: str) -> None:
        """Test helper to deterministically expire a lease in SQLite."""

        def _tx(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE run_leases SET expires_at_epoch = expires_at_epoch - 3600.0 "
                "WHERE lease_id = ?",
                (lease_id,),
            )

        self._run_write_tx(_tx)

    # ------------------------------------------------------------------
    # Idempotency Keys
    # ------------------------------------------------------------------

    def check_or_record_idempotency(
        self,
        idempotency_key: str,
        operation: str,
        run_id: str,
        payload_digest: str,
        response_dict: dict[str, JsonValue] | None = None,
    ) -> dict[str, JsonValue] | None:
        """Return stored response if key+digest match; raise on conflicting parameters."""
        if response_dict is None:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM idempotency_keys WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                if row is None:
                    return None
                if (
                    row["operation"] != operation
                    or row["run_id"] != run_id
                    or row["request_digest"] != payload_digest
                ):
                    raise IdempotencyConflictError(
                        f"Idempotency key {idempotency_key!r} reused with conflicting parameters"
                    )
                return parse_strict_json(row["response_json"])

        resp_json = json.dumps(response_dict, sort_keys=True, separators=(",", ":"))
        now = utc_now_iso()

        def _tx(conn: sqlite3.Connection) -> None:
            existing = conn.execute(
                "SELECT * FROM idempotency_keys WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if existing is not None:
                if (
                    existing["operation"] != operation
                    or existing["run_id"] != run_id
                    or existing["request_digest"] != payload_digest
                ):
                    raise IdempotencyConflictError(
                        f"Idempotency key {idempotency_key!r} reused with conflicting parameters"
                    )
                return
            conn.execute(
                """
                INSERT INTO idempotency_keys (
                    idempotency_key, operation, run_id, request_digest, response_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (idempotency_key, operation, run_id, payload_digest, resp_json, now),
            )

        self._run_write_tx(_tx)
        return response_dict

    # ------------------------------------------------------------------
    # Runs, Attempts, Events, Artifacts, Provenance
    # ------------------------------------------------------------------

    def create_run(
        self,
        run_id: str,
        spec: SimulationRunSpec,
        workspace_path: Path,
        *,
        synthetic: bool,
    ) -> SimulationRun:
        now = utc_now_iso()
        spec_dict = spec.to_dict()
        spec_json = json.dumps(spec_dict, sort_keys=True, separators=(",", ":"))
        spec_digest = spec.compute_digest()
        event_id = f"evt_{uuid.uuid4().hex[:16]}"

        def _tx(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                INSERT INTO runs (
                    run_id, schema_version, spec_json, spec_digest, status,
                    created_at, updated_at, current_attempt, workspace_path,
                    owner_token, cancellation_requested, last_error_json, synthetic,
                    fencing_epoch, reconciliation_required
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    CONTRACT_SCHEMA_VERSION,
                    spec_json,
                    spec_digest,
                    RunStatus.CREATED.value,
                    now,
                    now,
                    0,
                    str(workspace_path),
                    None,
                    0,
                    None,
                    1 if synthetic else 0,
                    0,
                    0,
                ),
            )
            conn.execute(
                """
                INSERT INTO events (
                    event_id, run_id, sequence_number, from_status, to_status,
                    timestamp, attempt_number, reason, actor
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    run_id,
                    1,
                    None,
                    RunStatus.CREATED.value,
                    now,
                    None,
                    "Run created",
                    "orchestrator",
                ),
            )

        self._run_write_tx(_tx)
        return self.get_run(run_id)

    def get_run(self, run_id: str) -> SimulationRun:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                raise RunNotFoundError(run_id)
            return self._row_to_run(row)

    def list_runs(
        self, *, status: RunStatus | None = None, limit: int = 100
    ) -> list[SimulationRun]:
        with self._connect() as conn:
            if status is not None:
                rows = conn.execute(
                    "SELECT * FROM runs WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                    (status.value, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM runs ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [self._row_to_run(r) for r in rows]

    def list_nonterminal_runs(self) -> list[SimulationRun]:
        active_or_pending = (
            RunStatus.CREATED.value,
            RunStatus.VALIDATING.value,
            RunStatus.READY.value,
            RunStatus.PREPARING.value,
            RunStatus.RUNNING.value,
            RunStatus.COLLECTING.value,
        )
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM runs WHERE status IN (?, ?, ?, ?, ?, ?) ORDER BY created_at ASC",
                active_or_pending,
            ).fetchall()
            return [self._row_to_run(r) for r in rows]

    def transition_run(
        self,
        run_id: str,
        to_status: RunStatus,
        *,
        reason: str = "",
        actor: str = "orchestrator",
        attempt_number: int | None = None,
        error: RunError | None = None,
        clear_owner: bool = False,
        update_current_attempt: int | None = None,
        fencing_token: FencingToken | None = None,
        mark_reconciliation_required: bool | None = None,
    ) -> SimulationRun:
        now = utc_now_iso()
        event_id = f"evt_{uuid.uuid4().hex[:16]}"
        error_json = json.dumps(error.to_dict(), sort_keys=True) if error is not None else None

        def _tx(conn: sqlite3.Connection) -> None:
            if fencing_token is not None:
                self._assert_valid_fence(conn, run_id, fencing_token)

            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                raise RunNotFoundError(run_id)
            from_status = RunStatus(row["status"])
            assert_valid_transition(from_status, to_status)

            seq_row = conn.execute(
                "SELECT COALESCE(MAX(sequence_number), 0) AS max_seq FROM events WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            next_seq = int(seq_row["max_seq"]) + 1

            new_owner = None if clear_owner else row["owner_token"]
            new_attempt = (
                update_current_attempt
                if update_current_attempt is not None
                else int(row["current_attempt"])
            )
            new_error_json = error_json if error is not None else row["last_error_json"]
            new_recon = (
                (1 if mark_reconciliation_required else 0)
                if mark_reconciliation_required is not None
                else int(row["reconciliation_required"])
            )

            conn.execute(
                """
                UPDATE runs
                SET status = ?, updated_at = ?, owner_token = ?,
                    current_attempt = ?, last_error_json = ?, reconciliation_required = ?
                WHERE run_id = ?
                """,
                (
                    to_status.value,
                    now,
                    new_owner,
                    new_attempt,
                    new_error_json,
                    new_recon,
                    run_id,
                ),
            )
            conn.execute(
                """
                INSERT INTO events (
                    event_id, run_id, sequence_number, from_status, to_status,
                    timestamp, attempt_number, reason, actor
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    run_id,
                    next_seq,
                    from_status.value,
                    to_status.value,
                    now,
                    attempt_number,
                    reason,
                    actor,
                ),
            )

        self._run_write_tx(_tx)
        return self.get_run(run_id)

    def acquire_execution_ownership(self, run_id: str, owner_token: str) -> SimulationRun:
        """Legacy v0.1.0 ownership helper preserved for compatibility."""
        now = utc_now_iso()

        def _tx(conn: sqlite3.Connection) -> None:
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                raise RunNotFoundError(run_id)
            status = RunStatus(row["status"])
            existing_owner = row["owner_token"]
            if status in ACTIVE_STATUSES or existing_owner is not None:
                raise ConcurrencyError(
                    f"Run {run_id!r} already has active execution ownership "
                    f"(status={status.value}, owner={existing_owner!r})"
                )
            if status != RunStatus.READY:
                raise ConcurrencyError(
                    f"Run {run_id!r} cannot be started from status {status.value}"
                )
            conn.execute(
                "UPDATE runs SET owner_token = ?, updated_at = ? WHERE run_id = ?",
                (owner_token, now, run_id),
            )

        self._run_write_tx(_tx)
        return self.get_run(run_id)

    def release_execution_ownership(self, run_id: str, owner_token: str) -> None:
        now = utc_now_iso()

        def _tx(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE runs SET owner_token = NULL, updated_at = ? "
                "WHERE run_id = ? AND owner_token = ?",
                (now, run_id, owner_token),
            )

        self._run_write_tx(_tx)

    def request_cancellation(self, run_id: str) -> SimulationRun:
        """Idempotently mark cancellation_requested = 1 on nonterminal runs only."""
        now = utc_now_iso()

        def _tx(conn: sqlite3.Connection) -> None:
            row = conn.execute("SELECT status FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                raise RunNotFoundError(run_id)
            if RunStatus(row["status"]) in TERMINAL_STATUSES:
                return
            conn.execute(
                "UPDATE runs SET cancellation_requested = 1, updated_at = ? WHERE run_id = ?",
                (now, run_id),
            )

        self._run_write_tx(_tx)
        return self.get_run(run_id)

    def create_attempt(
        self,
        run_id: str,
        attempt_number: int,
        owner_token: str,
        *,
        synthetic: bool,
        fencing_token: FencingToken | None = None,
        worker_session_id: str | None = None,
    ) -> RunAttempt:
        attempt_id = f"att_{uuid.uuid4().hex[:16]}"
        now = utc_now_iso()
        epoch = fencing_token.fencing_epoch if fencing_token is not None else 0

        def _tx(conn: sqlite3.Connection) -> None:
            if fencing_token is not None:
                self._assert_valid_fence(conn, run_id, fencing_token)
            conn.execute(
                """
                INSERT INTO attempts (
                    attempt_id, run_id, attempt_number, status, started_at,
                    finished_at, exit_code, worker_pid, owner_token, error_json,
                    synthetic, fencing_epoch, worker_session_id, process_identity_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    attempt_id,
                    run_id,
                    attempt_number,
                    RunStatus.PREPARING.value,
                    now,
                    None,
                    None,
                    None,
                    owner_token,
                    None,
                    1 if synthetic else 0,
                    epoch,
                    worker_session_id,
                    None,
                ),
            )
            conn.execute(
                "UPDATE runs SET current_attempt = ?, updated_at = ? WHERE run_id = ?",
                (attempt_number, now, run_id),
            )
            if fencing_token is not None:
                conn.execute(
                    "UPDATE run_leases SET attempt_id = ? WHERE lease_id = ?",
                    (attempt_id, fencing_token.lease_id),
                )

        self._run_write_tx(_tx)
        return self.get_attempt(run_id, attempt_number)

    def update_attempt(
        self,
        run_id: str,
        attempt_number: int,
        *,
        status: RunStatus,
        finished: bool = False,
        exit_code: int | None = None,
        worker_pid: int | None = None,
        error: RunError | None = None,
        fencing_token: FencingToken | None = None,
        process_identity: ProcessIdentity | None = None,
    ) -> RunAttempt:
        now = utc_now_iso()
        error_json = json.dumps(error.to_dict(), sort_keys=True) if error is not None else None
        proc_json = (
            json.dumps(process_identity.to_dict(), sort_keys=True)
            if process_identity is not None
            else None
        )

        def _tx(conn: sqlite3.Connection) -> None:
            if fencing_token is not None:
                self._assert_valid_fence(conn, run_id, fencing_token)
            row = conn.execute(
                "SELECT * FROM attempts WHERE run_id = ? AND attempt_number = ?",
                (run_id, attempt_number),
            ).fetchone()
            if row is None:
                raise PersistenceError(f"Attempt {attempt_number} not found for run {run_id}")
            finished_at = now if finished else row["finished_at"]
            new_exit = exit_code if exit_code is not None else row["exit_code"]
            new_pid = worker_pid if worker_pid is not None else row["worker_pid"]
            new_err = error_json if error is not None else row["error_json"]
            new_proc = proc_json if proc_json is not None else row["process_identity_json"]
            conn.execute(
                """
                UPDATE attempts
                SET status = ?, finished_at = ?, exit_code = ?, worker_pid = ?,
                    error_json = ?, process_identity_json = ?
                WHERE run_id = ? AND attempt_number = ?
                """,
                (
                    status.value,
                    finished_at,
                    new_exit,
                    new_pid,
                    new_err,
                    new_proc,
                    run_id,
                    attempt_number,
                ),
            )

        self._run_write_tx(_tx)
        return self.get_attempt(run_id, attempt_number)

    def get_attempt(self, run_id: str, attempt_number: int) -> RunAttempt:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM attempts WHERE run_id = ? AND attempt_number = ?",
                (run_id, attempt_number),
            ).fetchone()
            if row is None:
                raise PersistenceError(f"Attempt {attempt_number} not found for run {run_id}")
            return self._row_to_attempt(row)

    def get_attempt_process_identity(
        self, run_id: str, attempt_number: int
    ) -> ProcessIdentity | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT process_identity_json FROM attempts "
                "WHERE run_id = ? AND attempt_number = ?",
                (run_id, attempt_number),
            ).fetchone()
            if row is None or row["process_identity_json"] is None:
                return None
            return ProcessIdentity.from_dict(parse_strict_json(row["process_identity_json"]))

    def list_attempts(self, run_id: str) -> list[RunAttempt]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM attempts WHERE run_id = ? ORDER BY attempt_number ASC",
                (run_id,),
            ).fetchall()
            return [self._row_to_attempt(r) for r in rows]

    def get_events(self, run_id: str) -> list[RunEvent]:
        with self._connect() as conn:
            exists = conn.execute("SELECT 1 FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if exists is None:
                raise RunNotFoundError(run_id)
            rows = conn.execute(
                "SELECT * FROM events WHERE run_id = ? ORDER BY sequence_number ASC",
                (run_id,),
            ).fetchall()
            return [self._row_to_event(r) for r in rows]

    def register_artifact(
        self,
        artifact: ArtifactManifest,
        *,
        fencing_token: FencingToken | None = None,
    ) -> None:
        def _tx(conn: sqlite3.Connection) -> None:
            if fencing_token is not None:
                self._assert_valid_fence(conn, artifact.run_id, fencing_token)
            conn.execute(
                """
                INSERT INTO artifacts (
                    artifact_id, run_id, attempt_number, adapter_name, relative_path,
                    artifact_type, size_bytes, sha256, collected_at, synthetic
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    artifact.artifact_id,
                    artifact.run_id,
                    artifact.attempt_number,
                    artifact.adapter_name,
                    artifact.relative_path,
                    artifact.artifact_type,
                    artifact.size_bytes,
                    artifact.sha256,
                    artifact.collected_at,
                    1 if artifact.synthetic else 0,
                ),
            )

        self._run_write_tx(_tx)

    def get_artifacts(self, run_id: str) -> list[ArtifactManifest]:
        with self._connect() as conn:
            exists = conn.execute("SELECT 1 FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if exists is None:
                raise RunNotFoundError(run_id)
            rows = conn.execute(
                "SELECT * FROM artifacts WHERE run_id = ? "
                "ORDER BY attempt_number ASC, collected_at ASC",
                (run_id,),
            ).fetchall()
            return [self._row_to_artifact(r) for r in rows]

    def save_provenance(
        self,
        record: ProvenanceRecord,
        *,
        fencing_token: FencingToken | None = None,
    ) -> None:
        record_json = json.dumps(record.to_dict(), sort_keys=True, separators=(",", ":"))
        now = utc_now_iso()

        def _tx(conn: sqlite3.Connection) -> None:
            if fencing_token is not None:
                self._assert_valid_fence(conn, record.run_id, fencing_token)
            conn.execute(
                """
                INSERT OR REPLACE INTO provenance (
                    provenance_id, run_id, attempt_number, record_json, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    record.provenance_id,
                    record.run_id,
                    record.attempt_number,
                    record_json,
                    now,
                ),
            )

        self._run_write_tx(_tx)

    def get_provenance(self, run_id: str) -> list[ProvenanceRecord]:
        with self._connect() as conn:
            exists = conn.execute("SELECT 1 FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if exists is None:
                raise RunNotFoundError(run_id)
            rows = conn.execute(
                "SELECT record_json FROM provenance WHERE run_id = ? ORDER BY attempt_number ASC",
                (run_id,),
            ).fetchall()
            records: list[ProvenanceRecord] = []
            for row in rows:
                data = parse_strict_json(row["record_json"])
                records.append(self._dict_to_provenance(data))
            return records

    def save_recovery_decision(self, decision: RecoveryDecision) -> None:
        evidence_json = json.dumps(
            decision.evidence.to_dict(), sort_keys=True, separators=(",", ":")
        )

        def _tx(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                INSERT INTO recovery_decisions (
                    decision_id, run_id, classification, action_taken,
                    safe_to_retry, reason, evidence_json, decided_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    decision.decision_id,
                    decision.run_id,
                    decision.classification.value,
                    decision.action_taken,
                    1 if decision.safe_to_retry else 0,
                    decision.reason,
                    evidence_json,
                    decision.decided_at,
                ),
            )

        self._run_write_tx(_tx)

    def list_recovery_decisions(self, run_id: str) -> list[RecoveryDecision]:
        with self._connect() as conn:
            exists = conn.execute("SELECT 1 FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if exists is None:
                raise RunNotFoundError(run_id)
            rows = conn.execute(
                "SELECT * FROM recovery_decisions WHERE run_id = ? ORDER BY decided_at ASC",
                (run_id,),
            ).fetchall()
            out: list[RecoveryDecision] = []
            for row in rows:
                ev_raw = parse_strict_json(row["evidence_json"])
                proc_raw = ev_raw.get("process_identity")
                proc = ProcessIdentity.from_dict(proc_raw) if isinstance(proc_raw, dict) else None
                ev = RecoveryEvidence(
                    run_id=str(ev_raw["run_id"]),
                    attempt_id=str(ev_raw["attempt_id"])
                    if ev_raw["attempt_id"] is not None
                    else None,
                    lease_status=OwnershipStatus(str(ev_raw["lease_status"])),
                    worker_session_id=(
                        str(ev_raw["worker_session_id"])
                        if ev_raw["worker_session_id"] is not None
                        else None
                    ),
                    fencing_epoch=int(ev_raw["fencing_epoch"]),  # type: ignore[arg-type]
                    process_identity=proc,
                    classification=RecoveryClassification(str(ev_raw["classification"])),
                    details=str(ev_raw["details"]),
                    checked_at=str(ev_raw["checked_at"]),
                )
                out.append(
                    RecoveryDecision(
                        decision_id=row["decision_id"],
                        run_id=row["run_id"],
                        classification=RecoveryClassification(row["classification"]),
                        action_taken=row["action_taken"],
                        safe_to_retry=bool(row["safe_to_retry"]),
                        reason=row["reason"],
                        evidence=ev,
                        decided_at=row["decided_at"],
                    )
                )
            return out

    def mark_lease_expired_if_past_ttl(self, lease_id: str) -> bool:
        """Check SQLite clock and mark lease EXPIRED if past TTL."""

        def _tx(conn: sqlite3.Connection) -> bool:
            lease = conn.execute(
                "SELECT * FROM run_leases WHERE lease_id = ?", (lease_id,)
            ).fetchone()
            if lease is None:
                return True
            if lease["status"] != OwnershipStatus.ACTIVE.value:
                return str(lease["status"]) == OwnershipStatus.EXPIRED.value
            now_s = _sqlite_now_epoch(conn)
            if float(lease["expires_at_epoch"]) <= now_s:
                conn.execute(
                    "UPDATE run_leases SET status = ? WHERE lease_id = ?",
                    (OwnershipStatus.EXPIRED.value, lease_id),
                )
                return True
            return False

        return self._run_write_tx(_tx)

    def prepare_retry_atomically(self, run_id: str) -> SimulationRun:
        """Atomically validate retry eligibility and transition a retryable run to READY."""
        from ueso.errors import RecoveryAmbiguousError, ValidationError
        from ueso.lifecycle import RETRYABLE_TERMINAL_STATUSES

        now = utc_now_iso()
        event_id = f"evt_{uuid.uuid4().hex[:16]}"

        def _tx(conn: sqlite3.Connection) -> None:
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                raise RunNotFoundError(run_id)
            if int(row["reconciliation_required"]) == 1:
                raise RecoveryAmbiguousError(
                    f"Run {run_id!r} requires manual reconciliation before retry"
                )
            self._check_scheduler_hold(conn, run_id)
            from_status = RunStatus(row["status"])
            if from_status not in RETRYABLE_TERMINAL_STATUSES:
                raise ValidationError(
                    f"Run {run_id!r} cannot be retried from status {from_status.value}"
                )
            if bool(row["cancellation_requested"]):
                raise ValidationError(
                    f"Run {run_id!r} has a cancellation request and cannot be retried"
                )
            spec = SimulationRunSpec.from_dict(parse_strict_json(row["spec_json"]))
            cur_attempt = int(row["current_attempt"])
            if cur_attempt >= spec.retry_policy.max_attempts:
                raise ValidationError(
                    f"Run {run_id!r} has exhausted max_attempts ({spec.retry_policy.max_attempts})"
                )
            assert_valid_transition(from_status, RunStatus.READY)
            seq_row = conn.execute(
                "SELECT COALESCE(MAX(sequence_number), 0) AS max_seq FROM events WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            next_seq = int(seq_row["max_seq"]) + 1
            conn.execute(
                "UPDATE runs SET status = ?, updated_at = ?, owner_token = NULL WHERE run_id = ?",
                (RunStatus.READY.value, now, run_id),
            )
            conn.execute(
                """
                INSERT INTO events (
                    event_id, run_id, sequence_number, from_status, to_status,
                    timestamp, attempt_number, reason, actor
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    run_id,
                    next_seq,
                    from_status.value,
                    RunStatus.READY.value,
                    now,
                    cur_attempt,
                    f"Explicit retry requested after attempt {cur_attempt}",
                    "user",
                ),
            )

        self._run_write_tx(_tx)
        return self.get_run(run_id)

    def clear_reconciliation_flag(self, run_id: str) -> None:
        def _tx(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE runs SET reconciliation_required = 0, updated_at = ? WHERE run_id = ?",
                (utc_now_iso(), run_id),
            )

        self._run_write_tx(_tx)

    def get_run_reconciliation_required(self, run_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT reconciliation_required FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if row is None:
                raise RunNotFoundError(run_id)
            return bool(row["reconciliation_required"])

    # ------------------------------------------------------------------
    # Plugin Metadata, Authorizations & Bindings (v0.3.0)
    # ------------------------------------------------------------------

    def save_plugin_manifest(
        self,
        *,
        plugin_id: str,
        plugin_version: str,
        manifest_dict: dict[str, JsonValue],
        trust_level: str,
        registry_state: str,
    ) -> None:
        manifest_json = json.dumps(manifest_dict, sort_keys=True, separators=(",", ":"))
        now = utc_now_iso()

        def _tx(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                INSERT OR REPLACE INTO plugin_manifests (
                    plugin_id, plugin_version, manifest_json, trust_level,
                    registry_state, registered_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (plugin_id, plugin_version, manifest_json, trust_level, registry_state, now),
            )

        self._run_write_tx(_tx)

    def save_plugin_authorization(
        self,
        *,
        plugin_id: str,
        auth_dict: dict[str, JsonValue],
    ) -> None:
        auth_json = json.dumps(auth_dict, sort_keys=True, separators=(",", ":"))
        now = utc_now_iso()

        def _tx(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                INSERT OR REPLACE INTO plugin_authorizations (
                    plugin_id, auth_json, authorized_at
                ) VALUES (?, ?, ?)
                """,
                (plugin_id, auth_json, now),
            )

        self._run_write_tx(_tx)

    def bind_run_plugin(
        self,
        *,
        run_id: str,
        plugin_id: str,
        plugin_version: str,
        failure_category: str | None = None,
    ) -> None:
        now = utc_now_iso()

        def _tx(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                INSERT OR REPLACE INTO run_plugin_bindings (
                    run_id, plugin_id, plugin_version, failure_category, bound_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (run_id, plugin_id, plugin_version, failure_category, now),
            )

        self._run_write_tx(_tx)

    def get_run_plugin_binding(self, run_id: str) -> tuple[str, str, str | None] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT plugin_id, plugin_version, failure_category "
                "FROM run_plugin_bindings WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if row is None:
                return None
            fc = str(row["failure_category"]) if row["failure_category"] is not None else None
            return str(row["plugin_id"]), str(row["plugin_version"]), fc

    # ------------------------------------------------------------------
    # Row Mappers
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_worker_session(row: sqlite3.Row) -> WorkerSession:
        caps_raw = json.loads(row["capabilities_json"])
        return WorkerSession(
            session_id=row["session_id"],
            worker_id=row["worker_id"],
            pid=int(row["pid"]),
            hostname=row["hostname"],
            started_at=row["started_at"],
            last_heartbeat_at=row["last_heartbeat_at"],
            capabilities=tuple(WorkerCapability(c) for c in caps_raw),
            status=row["status"],
        )

    @staticmethod
    def _row_to_lease(row: sqlite3.Row) -> RunLease:
        return RunLease(
            lease_id=row["lease_id"],
            run_id=row["run_id"],
            attempt_id=row["attempt_id"],
            worker_id=row["worker_id"],
            worker_session_id=row["worker_session_id"],
            fencing_epoch=int(row["fencing_epoch"]),
            acquired_at=row["acquired_at"],
            expires_at=row["expires_at"],
            last_heartbeat_at=row["last_heartbeat_at"],
            status=OwnershipStatus(row["status"]),
            schema_version=row["schema_version"],
        )

    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> SimulationRun:
        spec_dict = parse_strict_json(row["spec_json"])
        spec = SimulationRunSpec.from_dict(spec_dict)
        last_error = (
            RunError.from_dict(parse_strict_json(row["last_error_json"]))
            if row["last_error_json"] is not None
            else None
        )
        return SimulationRun(
            schema_version=row["schema_version"],
            run_id=row["run_id"],
            spec=spec,
            spec_digest=row["spec_digest"],
            status=RunStatus(row["status"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            current_attempt=int(row["current_attempt"]),
            workspace_path=row["workspace_path"],
            owner_token=row["owner_token"],
            cancellation_requested=bool(row["cancellation_requested"]),
            last_error=last_error,
            synthetic=bool(row["synthetic"]),
        )

    @staticmethod
    def _row_to_attempt(row: sqlite3.Row) -> RunAttempt:
        error = (
            RunError.from_dict(parse_strict_json(row["error_json"]))
            if row["error_json"] is not None
            else None
        )
        return RunAttempt(
            attempt_id=row["attempt_id"],
            run_id=row["run_id"],
            attempt_number=int(row["attempt_number"]),
            status=RunStatus(row["status"]),
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            exit_code=row["exit_code"],
            worker_pid=row["worker_pid"],
            owner_token=row["owner_token"],
            error=error,
            synthetic=bool(row["synthetic"]),
        )

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> RunEvent:
        from_val = row["from_status"]
        return RunEvent(
            event_id=row["event_id"],
            run_id=row["run_id"],
            sequence_number=int(row["sequence_number"]),
            from_status=RunStatus(from_val) if from_val is not None else None,
            to_status=RunStatus(row["to_status"]),
            timestamp=row["timestamp"],
            attempt_number=row["attempt_number"],
            reason=row["reason"],
            actor=row["actor"],
        )

    @staticmethod
    def _row_to_artifact(row: sqlite3.Row) -> ArtifactManifest:
        return ArtifactManifest(
            artifact_id=row["artifact_id"],
            run_id=row["run_id"],
            attempt_number=int(row["attempt_number"]),
            adapter_name=row["adapter_name"],
            relative_path=row["relative_path"],
            artifact_type=row["artifact_type"],
            size_bytes=int(row["size_bytes"]),
            sha256=row["sha256"],
            collected_at=row["collected_at"],
            synthetic=bool(row["synthetic"]),
        )

    @staticmethod
    def _dict_to_provenance(data: dict[str, JsonValue]) -> ProvenanceRecord:
        inputs_raw = data.get("input_manifest", [])
        outputs_raw = data.get("output_manifest", [])
        if not isinstance(inputs_raw, list) or not isinstance(outputs_raw, list):
            raise PersistenceError("Corrupted provenance manifest")
        inputs = tuple(SimulationInput.from_dict(x) for x in inputs_raw if isinstance(x, dict))
        outputs: list[ArtifactManifest] = []
        for item in outputs_raw:
            if not isinstance(item, dict):
                continue
            outputs.append(
                ArtifactManifest(
                    artifact_id=str(item["artifact_id"]),
                    run_id=str(item["run_id"]),
                    attempt_number=int(item["attempt_number"]),  # type: ignore[arg-type]
                    adapter_name=str(item["adapter_name"]),
                    relative_path=str(item["relative_path"]),
                    artifact_type=str(item["artifact_type"]),
                    size_bytes=int(item["size_bytes"]),  # type: ignore[arg-type]
                    sha256=str(item["sha256"]),
                    collected_at=str(item["collected_at"]),
                    synthetic=bool(item.get("synthetic", False)),
                )
            )
        return ProvenanceRecord(
            provenance_id=str(data["provenance_id"]),
            run_id=str(data["run_id"]),
            attempt_number=int(data["attempt_number"]),  # type: ignore[arg-type]
            ueso_version=str(data["ueso_version"]),
            spec_digest=str(data["spec_digest"]),
            adapter_name=str(data["adapter_name"]),
            adapter_version=str(data["adapter_version"]),
            input_manifest=inputs,
            output_manifest=tuple(outputs),
            started_at=str(data["started_at"]),
            finished_at=str(data["finished_at"]) if data["finished_at"] is not None else None,
            terminal_status=RunStatus(str(data["terminal_status"])),
            runtime_platform=str(data["runtime_platform"]),
            python_version=str(data["python_version"]),
            synthetic=bool(data.get("synthetic", False)),
        )

    # ------------------------------------------------------------------
    # Durable compute reservation ledger & integration journal (v0.3.4)
    # ------------------------------------------------------------------

    _VALID_RESERVATION_TRANSITIONS: dict[ReservationState, frozenset[ReservationState]] = {
        ReservationState.REQUESTED: frozenset(
            {
                ReservationState.ADMITTED,
                ReservationState.RELEASED,
                ReservationState.RECONCILIATION_REQUIRED,
            }
        ),
        ReservationState.ADMITTED: frozenset(
            {
                ReservationState.RELEASE_PENDING,
                ReservationState.RELEASED,
                ReservationState.RECONCILIATION_REQUIRED,
            }
        ),
        ReservationState.RELEASE_PENDING: frozenset(
            {
                ReservationState.RELEASED,
                ReservationState.RECONCILIATION_REQUIRED,
            }
        ),
        ReservationState.RECONCILIATION_REQUIRED: frozenset({ReservationState.RELEASED}),
        ReservationState.RELEASED: frozenset(),
    }

    @staticmethod
    def _row_to_reservation(row: sqlite3.Row) -> ComputeReservationRecord:
        return ComputeReservationRecord(
            reservation_id=str(row["reservation_id"]),
            run_id=str(row["run_id"]),
            attempt_number=int(row["attempt_number"]),
            assignment_id=str(row["assignment_id"]) if row["assignment_id"] is not None else None,
            worker_id=str(row["worker_id"]),
            resources=RunResources(
                cpu_cores=int(row["cpu_cores"]),
                memory_mb=int(row["memory_mb"]),
                scratch_mb=int(row["scratch_mb"]),
            ),
            owner_session_id=str(row["owner_session_id"]),
            fencing_epoch=int(row["fencing_epoch"]),
            state=ReservationState(str(row["state"])),
            release_outcome=(
                str(row["release_outcome"]) if row["release_outcome"] is not None else None
            ),
            failure_classification=(
                str(row["failure_classification"])
                if row["failure_classification"] is not None
                else None
            ),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            last_reconciled_at=(
                str(row["last_reconciled_at"]) if row["last_reconciled_at"] is not None else None
            ),
        )

    def create_reservation(
        self,
        *,
        run_id: str,
        attempt_number: int,
        worker_id: str,
        resources: RunResources,
        owner_session_id: str,
        fencing_epoch: int,
        assignment_id: str | None = None,
        state: ReservationState = ReservationState.REQUESTED,
    ) -> ComputeReservationRecord:
        """Persist a new compute reservation atomically with fencing check."""

        def _tx(conn: sqlite3.Connection) -> ComputeReservationRecord:
            run_row = conn.execute(
                "SELECT fencing_epoch FROM runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if run_row is None:
                raise RunNotFoundError(f"Run {run_id!r} not found")
            self._check_scheduler_hold(conn, run_id)
            current_epoch = int(run_row["fencing_epoch"])
            if fencing_epoch != current_epoch:
                raise StaleFencingTokenError(
                    f"Reservation epoch {fencing_epoch} differs from run epoch {current_epoch}"
                )
            # Epoch zero supports local placement before the first lease.
            if current_epoch:
                lease = conn.execute(
                    "SELECT lease_id FROM run_leases WHERE run_id = ? AND fencing_epoch = ?",
                    (run_id, current_epoch),
                ).fetchone()
                if lease is None:
                    raise StaleFencingTokenError("Missing reservation lease")
                self._assert_valid_fence(
                    conn,
                    run_id,
                    FencingToken(
                        run_id=run_id,
                        fencing_epoch=current_epoch,
                        worker_session_id=owner_session_id,
                        lease_id=lease["lease_id"],
                    ),
                )
            existing_max = conn.execute(
                "SELECT COALESCE(MAX(fencing_epoch), -1) AS max_ep FROM compute_reservations "
                "WHERE run_id = ? AND attempt_number = ?",
                (run_id, attempt_number),
            ).fetchone()
            if existing_max is not None and fencing_epoch <= int(existing_max["max_ep"]):
                raise StaleFencingTokenError(
                    f"Stale reservation fencing epoch {fencing_epoch} for {run_id}:{attempt_number}"
                )
            now = utc_now_iso()
            res_id = f"res_{uuid.uuid4().hex[:16]}"
            conn.execute(
                """
                INSERT INTO compute_reservations (
                    reservation_id, run_id, attempt_number, assignment_id, worker_id,
                    cpu_cores, memory_mb, scratch_mb, owner_session_id, fencing_epoch,
                    state, release_outcome, failure_classification, created_at, updated_at,
                    last_reconciled_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?, NULL)
                """,
                (
                    res_id,
                    run_id,
                    attempt_number,
                    assignment_id,
                    worker_id,
                    resources.cpu_cores,
                    resources.memory_mb,
                    resources.scratch_mb,
                    owner_session_id,
                    fencing_epoch,
                    state.value,
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM compute_reservations WHERE reservation_id = ?",
                (res_id,),
            ).fetchone()
            assert row is not None
            return self._row_to_reservation(row)

        return self._run_write_tx(_tx)

    def transition_reservation(
        self,
        reservation_id: str,
        to_state: ReservationState,
        *,
        owner_session_id: str,
        fencing_epoch: int,
        assignment_id: str | None = None,
        worker_id: str | None = None,
        release_outcome: str | None = None,
        failure_classification: str | None = None,
        reconcile: bool = False,
    ) -> tuple[ComputeReservationRecord, bool]:
        """Transition a reservation atomically; returns (record, already_terminal)."""

        def _tx(conn: sqlite3.Connection) -> tuple[ComputeReservationRecord, bool]:
            row = conn.execute(
                "SELECT * FROM compute_reservations WHERE reservation_id = ?",
                (reservation_id,),
            ).fetchone()
            if row is None:
                raise PersistenceError(f"Reservation {reservation_id!r} not found")
            current = self._row_to_reservation(row)

            if fencing_epoch != current.fencing_epoch or (
                not reconcile and owner_session_id != current.owner_session_id
            ):
                raise StaleFencingTokenError(
                    f"Owner or epoch mismatch for reservation {reservation_id!r}"
                )

            if current.state == ReservationState.RELEASED:
                return current, True

            allowed = self._VALID_RESERVATION_TRANSITIONS.get(current.state, frozenset())
            if to_state not in allowed:
                raise ConcurrencyError(
                    f"Invalid reservation transition {current.state.value} -> {to_state.value}"
                )

            now = utc_now_iso()
            reconciled_at = now if reconcile else current.last_reconciled_at
            conn.execute(
                """
                UPDATE compute_reservations
                SET state = ?,
                    assignment_id = COALESCE(?, assignment_id),
                    worker_id = COALESCE(?, worker_id),
                    release_outcome = COALESCE(?, release_outcome),
                    failure_classification = COALESCE(?, failure_classification),
                    updated_at = ?,
                    last_reconciled_at = ?
                WHERE reservation_id = ?
                """,
                (
                    to_state.value,
                    assignment_id,
                    worker_id,
                    release_outcome,
                    failure_classification,
                    now,
                    reconciled_at,
                    reservation_id,
                ),
            )
            updated = conn.execute(
                "SELECT * FROM compute_reservations WHERE reservation_id = ?",
                (reservation_id,),
            ).fetchone()
            assert updated is not None
            return self._row_to_reservation(updated), False

        return self._run_write_tx(_tx)

    def get_reservation(self, reservation_id: str) -> ComputeReservationRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM compute_reservations WHERE reservation_id = ?",
                (reservation_id,),
            ).fetchone()
            return self._row_to_reservation(row) if row is not None else None

    def list_reservations(
        self,
        run_id: str | None = None,
        *,
        unresolved_only: bool = False,
    ) -> list[ComputeReservationRecord]:
        with self._connect() as conn:
            if run_id is not None and unresolved_only:
                rows = conn.execute(
                    "SELECT * FROM compute_reservations "
                    "WHERE run_id = ? AND state != ? ORDER BY created_at ASC",
                    (run_id, ReservationState.RELEASED.value),
                ).fetchall()
            elif run_id is not None:
                rows = conn.execute(
                    "SELECT * FROM compute_reservations WHERE run_id = ? ORDER BY created_at ASC",
                    (run_id,),
                ).fetchall()
            elif unresolved_only:
                rows = conn.execute(
                    "SELECT * FROM compute_reservations WHERE state != ? ORDER BY created_at ASC",
                    (ReservationState.RELEASED.value,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM compute_reservations ORDER BY created_at ASC"
                ).fetchall()
            return [self._row_to_reservation(r) for r in rows]

    def append_integration_journal(
        self,
        *,
        correlation_id: str,
        sequence_number: int,
        stage: str,
        component: str,
        run_id: str,
        attempt_number: int,
        outcome: str,
        error_code: str | None = None,
        duration_ms: float = 0.0,
    ) -> IntegrationJournalRecord:
        """Persist an append-only cross-component integration event durably in SQLite."""

        def _tx(conn: sqlite3.Connection) -> IntegrationJournalRecord:
            journal_id = f"jrn_{uuid.uuid4().hex[:16]}"
            now = utc_now_iso()
            conn.execute(
                """
                INSERT INTO integration_journal (
                    journal_id, correlation_id, sequence_number, schema_version,
                    stage, component, run_id, attempt_number, outcome, error_code,
                    duration_ms, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    journal_id,
                    correlation_id,
                    sequence_number,
                    CONTRACT_SCHEMA_VERSION,
                    stage,
                    component,
                    run_id,
                    attempt_number,
                    outcome,
                    error_code,
                    duration_ms,
                    now,
                ),
            )
            return IntegrationJournalRecord(
                journal_id=journal_id,
                correlation_id=correlation_id,
                sequence_number=sequence_number,
                stage=stage,
                component=component,
                run_id=run_id,
                attempt_number=attempt_number,
                outcome=outcome,
                error_code=error_code,
                duration_ms=duration_ms,
                recorded_at=now,
            )

        return self._run_write_tx(_tx)

    def list_integration_journal(
        self,
        *,
        run_id: str | None = None,
        correlation_id: str | None = None,
    ) -> list[IntegrationJournalRecord]:
        with self._connect() as conn:
            if run_id is not None and correlation_id is not None:
                rows = conn.execute(
                    "SELECT * FROM integration_journal "
                    "WHERE run_id = ? AND correlation_id = ? ORDER BY sequence_number ASC",
                    (run_id, correlation_id),
                ).fetchall()
            elif run_id is not None:
                rows = conn.execute(
                    "SELECT * FROM integration_journal WHERE run_id = ? "
                    "ORDER BY sequence_number ASC",
                    (run_id,),
                ).fetchall()
            elif correlation_id is not None:
                rows = conn.execute(
                    "SELECT * FROM integration_journal WHERE correlation_id = ? "
                    "ORDER BY sequence_number ASC",
                    (correlation_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM integration_journal ORDER BY sequence_number ASC"
                ).fetchall()
            return [
                IntegrationJournalRecord(
                    journal_id=str(r["journal_id"]),
                    correlation_id=str(r["correlation_id"]),
                    sequence_number=int(r["sequence_number"]),
                    schema_version=str(r["schema_version"]),
                    stage=str(r["stage"]),
                    component=str(r["component"]),
                    run_id=str(r["run_id"]),
                    attempt_number=int(r["attempt_number"]),
                    outcome=str(r["outcome"]),
                    error_code=str(r["error_code"]) if r["error_code"] is not None else None,
                    duration_ms=float(r["duration_ms"]),
                    recorded_at=str(r["recorded_at"]),
                )
                for r in rows
            ]
