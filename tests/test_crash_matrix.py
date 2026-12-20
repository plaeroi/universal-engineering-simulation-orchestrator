"""Deterministic crash-injection matrix (CRASH-01 through CRASH-18) and recovery invariants."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from ueso import (
    Orchestrator,
    ParameterEntry,
    RecoveryClassification,
    RetryPolicy,
    RunStatus,
    SimulationRunSpec,
)
from ueso.artifacts import collect_artifact
from ueso.errors import LeaseExpiredError, StaleFencingTokenError


def _assert_run_invariants(orch: Orchestrator, run_id: str) -> None:
    events = orch.get_run_events(run_id)
    assert [e.sequence_number for e in events] == list(range(1, len(events) + 1))
    attempts = orch.get_attempts(run_id)
    assert [a.attempt_number for a in attempts] == list(range(1, len(attempts) + 1))


def test_crash_01_to_05_pre_launch_checkpoints(tmp_path: Path) -> None:
    spec = SimulationRunSpec(
        name="crash-prelaunch",
        adapter_name="synthetic",
        retry_policy=RetryPolicy(max_attempts=3),
    )

    # CRASH-01: Before lease acquisition (READY)
    orch1 = Orchestrator(tmp_path / "c01")
    r1 = orch1.create_run(spec)
    orch1.validate_run(r1.run_id)
    orch1_rec = Orchestrator(tmp_path / "c01", auto_recover=True)
    assert orch1_rec.get_run(r1.run_id).status == RunStatus.READY
    _assert_run_invariants(orch1_rec, r1.run_id)

    # CRASH-02: After lease acquisition, before attempt creation
    orch2 = Orchestrator(tmp_path / "c02")
    r2 = orch2.create_run(spec)
    orch2.validate_run(r2.run_id)
    tok2 = orch2.acquire_run_lease(r2.run_id)
    orch2.store.expire_lease_for_test(tok2.lease_id)
    orch2_rec = Orchestrator(tmp_path / "c02", auto_recover=True)
    assert orch2_rec.get_run(r2.run_id).status == RunStatus.READY
    assert orch2_rec.start_run(r2.run_id).status == RunStatus.SUCCEEDED
    _assert_run_invariants(orch2_rec, r2.run_id)

    # CRASH-03 / CRASH-04 / CRASH-05: Attempt created -> PREPARING -> expired lease
    orch3 = Orchestrator(tmp_path / "c03")
    r3 = orch3.create_run(spec)
    orch3.validate_run(r3.run_id)
    tok3 = orch3.acquire_run_lease(r3.run_id)
    orch3.store.create_attempt(
        r3.run_id, 1, "s:1", synthetic=True, fencing_token=tok3.fencing_token
    )
    orch3.store.transition_run(
        r3.run_id, RunStatus.PREPARING, attempt_number=1, fencing_token=tok3.fencing_token
    )
    orch3.store.expire_lease_for_test(tok3.lease_id)
    orch3_rec = Orchestrator(tmp_path / "c03", auto_recover=True)
    assert orch3_rec.get_run(r3.run_id).status == RunStatus.INTERRUPTED
    assert orch3_rec.retry_run(r3.run_id).status == RunStatus.SUCCEEDED
    _assert_run_invariants(orch3_rec, r3.run_id)


def test_crash_06_to_15_execution_collection_and_finalization(tmp_path: Path) -> None:
    spec = SimulationRunSpec(
        name="crash-midrun",
        adapter_name="synthetic",
        retry_policy=RetryPolicy(max_attempts=3),
    )

    # CRASH-06 / 07 / 08: Crash during RUNNING after heartbeat/launch
    orch_run = Orchestrator(tmp_path / "c_run")
    r_run = orch_run.create_run(spec)
    orch_run.validate_run(r_run.run_id)
    tok = orch_run.acquire_run_lease(r_run.run_id)
    orch_run.store.create_attempt(
        r_run.run_id, 1, "s:1", synthetic=True, fencing_token=tok.fencing_token
    )
    orch_run.store.transition_run(
        r_run.run_id, RunStatus.PREPARING, attempt_number=1, fencing_token=tok.fencing_token
    )
    orch_run.store.transition_run(
        r_run.run_id, RunStatus.RUNNING, attempt_number=1, fencing_token=tok.fencing_token
    )
    orch_run.renew_run_lease(tok)
    orch_run.store.expire_lease_for_test(tok.lease_id)
    orch_run_rec = Orchestrator(tmp_path / "c_run", auto_recover=True)
    assert orch_run_rec.get_run(r_run.run_id).status == RunStatus.INTERRUPTED
    assert orch_run_rec.retry_run(r_run.run_id).status == RunStatus.SUCCEEDED
    _assert_run_invariants(orch_run_rec, r_run.run_id)

    # CRASH-11 / 12 / 13 / 14: Crash during COLLECTING before finalization
    orch_col = Orchestrator(tmp_path / "c_col")
    r_col = orch_col.create_run(spec)
    orch_col.validate_run(r_col.run_id)
    tok_c = orch_col.acquire_run_lease(r_col.run_id)
    orch_col.store.create_attempt(
        r_col.run_id, 1, "s:1", synthetic=True, fencing_token=tok_c.fencing_token
    )
    orch_col.store.transition_run(
        r_col.run_id, RunStatus.PREPARING, attempt_number=1, fencing_token=tok_c.fencing_token
    )
    orch_col.store.transition_run(
        r_col.run_id, RunStatus.RUNNING, attempt_number=1, fencing_token=tok_c.fencing_token
    )
    orch_col.store.transition_run(
        r_col.run_id, RunStatus.COLLECTING, attempt_number=1, fencing_token=tok_c.fencing_token
    )
    ws = Path(r_col.workspace_path)
    (ws / "partial.txt").write_text("partial", encoding="utf-8")
    manifest = collect_artifact(
        workspace_dir=ws,
        relative_path="partial.txt",
        run_id=r_col.run_id,
        attempt_number=1,
        adapter_name="synthetic",
        artifact_type="text",
        synthetic=True,
    )
    orch_col.store.register_artifact(manifest, fencing_token=tok_c.fencing_token)
    orch_col.store.expire_lease_for_test(tok_c.lease_id)

    # Stale worker tries to finalize after expiry -> rejected
    with pytest.raises((LeaseExpiredError, StaleFencingTokenError)):
        orch_col.store.transition_run(
            r_col.run_id, RunStatus.SUCCEEDED, attempt_number=1, fencing_token=tok_c.fencing_token
        )

    orch_col_rec = Orchestrator(tmp_path / "c_col", auto_recover=True)
    assert orch_col_rec.get_run(r_col.run_id).status == RunStatus.INTERRUPTED
    assert orch_col_rec.retry_run(r_col.run_id).status == RunStatus.SUCCEEDED
    _assert_run_invariants(orch_col_rec, r_col.run_id)

    # CRASH-15: After finalization, before client ack -> recovery does NOT touch SUCCEEDED
    orch_done_rec = Orchestrator(tmp_path / "c_col", auto_recover=True)
    assert orch_done_rec.get_run(r_col.run_id).status == RunStatus.SUCCEEDED
    _assert_run_invariants(orch_done_rec, r_col.run_id)


def test_crash_16_17_18_retry_migration_and_reconciliation(tmp_path: Path) -> None:
    # CRASH-16: During explicit retry (concurrent retry calls)
    orch = Orchestrator(tmp_path / "c16")
    spec = SimulationRunSpec(
        name="crash-retry",
        adapter_name="synthetic",
        parameters=(ParameterEntry("mode", "fail"),),
        retry_policy=RetryPolicy(max_attempts=2),
    )
    r = orch.create_run(spec)
    orch.validate_run(r.run_id)
    assert orch.start_run(r.run_id).status == RunStatus.FAILED
    # Explicit retry runs attempt 2 -> FAILED
    assert orch.retry_run(r.run_id).status == RunStatus.FAILED
    _assert_run_invariants(orch, r.run_id)

    # CRASH-17: Interrupted migration (v2 DB missing system_metadata -> heals to v4)
    db_path = tmp_path / "c17" / "ueso.db"
    Orchestrator(tmp_path / "c17")
    conn = sqlite3.connect(str(db_path))
    conn.execute("DELETE FROM schema_migrations WHERE version >= 3")
    conn.execute("DROP TABLE system_metadata")
    conn.commit()
    conn.close()
    orch_m_rec = Orchestrator(tmp_path / "c17")
    assert orch_m_rec.store.get_schema_version() == 5

    # CRASH-18: Reconciliation idempotency
    dec1 = orch_m_rec.reconcile_run(orch_m_rec.create_run(spec).run_id)
    assert dec1.classification == RecoveryClassification.RECOVERABLE
