"""Tests for SQLite schema migrations (v0.1.0 -> v0.2.0), integrity, and error handling."""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING

import pytest

from ueso.contracts import RunStatus, SimulationRunSpec
from ueso.errors import MigrationError
from ueso.persistence import DB_SCHEMA_VERSION, RunStore

if TYPE_CHECKING:
    from pathlib import Path


def _create_legacy_v1_db(db_path: Path) -> str:
    """Create a realistic v0.1.0 SQLite database without schema_migrations."""
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE runs (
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
            synthetic INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE attempts (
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
            UNIQUE(run_id, attempt_number)
        );
        CREATE TABLE events (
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
        CREATE TABLE artifacts (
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
        CREATE TABLE provenance (
            provenance_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
            attempt_number INTEGER NOT NULL,
            record_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(run_id, attempt_number)
        );
        """
    )
    spec = SimulationRunSpec(name="legacy-sim", adapter_name="synthetic")
    run_id = "run_legacy_001"
    conn.execute(
        """
        INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            run_id,
            "1.0.0",
            json.dumps(spec.to_dict()),
            spec.compute_digest(),
            RunStatus.SUCCEEDED.value,
            "2026-01-01T00:00:00Z",
            "2026-01-01T00:01:00Z",
            1,
            str(db_path.parent / "workspaces" / run_id),
            None,
            0,
            None,
            1,
        ),
    )
    conn.execute(
        """
        INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "evt_legacy_1",
            run_id,
            1,
            None,
            RunStatus.CREATED.value,
            "2026-01-01T00:00:00Z",
            None,
            "Run created",
            "orchestrator",
        ),
    )
    conn.commit()
    conn.close()
    return run_id


def test_fresh_database_initializes_v2(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "ueso.db")
    assert store.get_schema_version() == DB_SCHEMA_VERSION


def test_legacy_v1_database_migrates_preserving_data_and_is_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "ueso.db"
    run_id = _create_legacy_v1_db(db_path)

    store1 = RunStore(db_path)
    assert store1.get_schema_version() == DB_SCHEMA_VERSION
    legacy_run = store1.get_run(run_id)
    assert legacy_run.status == RunStatus.SUCCEEDED
    assert legacy_run.spec.name == "legacy-sim"
    assert len(store1.get_events(run_id)) == 1

    # Repeated migration is safe and idempotent
    store2 = RunStore(db_path)
    assert store2.get_schema_version() == DB_SCHEMA_VERSION
    assert store2.get_run(run_id).status == RunStatus.SUCCEEDED


def test_unsupported_future_schema_rejected(tmp_path: Path) -> None:
    db_path = tmp_path / "future.db"
    RunStore(db_path)
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT INTO schema_migrations (version, applied_at, description) "
        "VALUES (99, '2027-01-01T00:00:00Z', 'future')"
    )
    conn.commit()
    conn.close()

    with pytest.raises(MigrationError, match="Unsupported future database schema"):
        RunStore(db_path)


def test_corrupted_schema_missing_table_rejected(tmp_path: Path) -> None:
    db_path = tmp_path / "corrupt_schema.db"
    RunStore(db_path)
    conn = sqlite3.connect(str(db_path))
    conn.execute("DROP TABLE run_leases")
    conn.commit()
    conn.close()

    with pytest.raises(MigrationError, match="missing required tables"):
        RunStore(db_path)


def test_corrupted_sqlite_file_rejected(tmp_path: Path) -> None:
    db_path = tmp_path / "not_sqlite.db"
    db_path.write_bytes(b"THIS IS NOT A VALID SQLITE DATABASE FILE")
    with pytest.raises(MigrationError, match="Database corruption"):
        RunStore(db_path)
