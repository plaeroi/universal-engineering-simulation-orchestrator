"""Tests for crash injection, process identity reconciliation, races, and v0.2.0 CLI."""

from __future__ import annotations

import json
import os
import sys
from typing import TYPE_CHECKING

import pytest

from ueso import (
    Orchestrator,
    ProcessIdentity,
    RecoveryClassification,
    RetryPolicy,
    RunStatus,
    SimulationRunSpec,
)
from ueso.cli import main as cli_main
from ueso.contracts import utc_now_iso
from ueso.errors import IdempotencyConflictError, RecoveryAmbiguousError

if TYPE_CHECKING:
    from pathlib import Path


def test_crash_recovery_idempotent_and_preserves_history(tmp_path: Path) -> None:
    orch1 = Orchestrator(tmp_path)
    spec = SimulationRunSpec(
        name="crash-before-launch",
        adapter_name="synthetic",
        retry_policy=RetryPolicy(max_attempts=2),
    )
    run = orch1.create_run(spec)
    orch1.validate_run(run.run_id)
    tok = orch1.acquire_run_lease(run.run_id)
    orch1.store.create_attempt(
        run.run_id, 1, "sess:1", synthetic=True, fencing_token=tok.fencing_token
    )
    orch1.store.transition_run(
        run.run_id, RunStatus.PREPARING, attempt_number=1, fencing_token=tok.fencing_token
    )
    orch1.store.expire_lease_for_test(tok.lease_id)

    orch2 = Orchestrator(tmp_path, auto_recover=True)
    assert orch2.get_run(run.run_id).status == RunStatus.INTERRUPTED
    decisions_1 = orch2.get_recovery_evidence(run.run_id)
    assert len(decisions_1) == 1
    assert decisions_1[0].classification == RecoveryClassification.RECOVERABLE
    assert decisions_1[0].safe_to_retry is True

    events_count = len(orch2.get_run_events(run.run_id))

    # Repeated recovery must not duplicate events or decisions
    orch2.recover_interrupted_runs()
    assert len(orch2.get_run_events(run.run_id)) == events_count
    assert len(orch2.get_recovery_evidence(run.run_id)) == 1


def _ambiguous_worker(tmp_path: Path) -> tuple[Orchestrator, str, str]:
    orch1 = Orchestrator(tmp_path)
    spec = SimulationRunSpec(
        name="ambiguous-proc",
        adapter_name="synthetic",
        retry_policy=RetryPolicy(max_attempts=2),
    )
    run = orch1.create_run(spec)
    orch1.validate_run(run.run_id)
    tok = orch1.acquire_run_lease(run.run_id)
    att = orch1.store.create_attempt(
        run.run_id, 1, "sess:1", synthetic=False, fencing_token=tok.fencing_token
    )
    orch1.store.transition_run(
        run.run_id, RunStatus.PREPARING, attempt_number=1, fencing_token=tok.fencing_token
    )
    orch1.store.transition_run(
        run.run_id, RunStatus.RUNNING, attempt_number=1, fencing_token=tok.fencing_token
    )
    # Record a live PID (our own PID) without process_create_time -> PROCESS_AMBIGUOUS
    proc_id = ProcessIdentity(
        pid=os.getpid(),
        pgid=None,
        executable=sys.executable,
        launch_timestamp=utc_now_iso(),
        worker_session_id=tok.worker_session_id,
        attempt_id=att.attempt_id,
        process_create_time=None,
    )
    orch1.store.update_attempt(
        run.run_id,
        1,
        status=RunStatus.RUNNING,
        worker_pid=os.getpid(),
        process_identity=proc_id,
        fencing_token=tok.fencing_token,
    )
    return orch1, run.run_id, tok.lease_id


def test_missing_decision_preserves_manual_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, rid, lease_id = _ambiguous_worker(tmp_path)
    owner.store.expire_lease_for_test(lease_id)

    def crash(*args: object) -> None:
        raise RuntimeError("lost decision")

    monkeypatch.setattr(owner.store, "save_recovery_decision", crash)
    with pytest.raises(RuntimeError, match="lost decision"):
        owner.recover_interrupted_runs()
    restarted = Orchestrator(tmp_path)
    assert restarted.store.get_run_reconciliation_required(rid)
    decision = restarted.reconcile_run(rid)
    assert not decision.safe_to_retry
    assert decision.classification == RecoveryClassification.MANUAL_RECONCILIATION_REQUIRED


def test_manual_gate_preserves_scheduler_capacity(tmp_path: Path) -> None:
    pytest.importorskip("icd")
    from ueso import RunResources
    from ueso.contracts import ReservationState
    from ueso.errors import OwnershipConflictError
    from ueso.integrations import ComputeDispatcherIntegration

    owner, rid, lease_id = _ambiguous_worker(tmp_path)
    dispatcher = ComputeDispatcherIntegration()
    resources = RunResources(cpu_cores=1, memory_mb=512, scratch_mb=512)
    _, scheduler, _ = dispatcher.reserve_durable(owner, rid, 1, resources)
    owner.store.expire_lease_for_test(lease_id)
    restarted = Orchestrator(tmp_path)
    for _ in range(2):
        pending = dispatcher.reconcile_reservations(restarted, scheduler=scheduler)
        assert scheduler.ledger.used.slots == 1
        assert pending[0].state == ReservationState.RECONCILIATION_REQUIRED
    restarted.reconcile_run(rid, resolve_ambiguous=True)
    before = restarted.get_run_events(rid)
    with pytest.raises(OwnershipConflictError):
        restarted.retry_run(rid)
    assert restarted.get_run(rid).status == RunStatus.INTERRUPTED
    assert restarted.get_run_events(rid) == before
    released = dispatcher.reconcile_reservations(restarted, scheduler=scheduler)
    assert released[0].state == ReservationState.RELEASED
    assert scheduler.ledger.used.slots == 0
    assert restarted.retry_run(rid).status == RunStatus.SUCCEEDED


def test_ambiguous_process_blocks_unsafe_relaunch_until_reconciled(tmp_path: Path) -> None:
    orch1, rid, lease_id = _ambiguous_worker(tmp_path)
    orch1.store.expire_lease_for_test(lease_id)
    orch2 = Orchestrator(tmp_path, auto_recover=True)
    run = orch2.get_run(rid)
    assert run.status == RunStatus.INTERRUPTED
    decisions = orch2.get_recovery_evidence(run.run_id)
    assert decisions[-1].classification == RecoveryClassification.MANUAL_RECONCILIATION_REQUIRED
    assert decisions[-1].safe_to_retry is False

    # Automatic/explicit retry is blocked until operator resolves ambiguous reconciliation
    with pytest.raises(RecoveryAmbiguousError):
        orch2.retry_run(run.run_id)

    resolved = orch2.reconcile_run(run.run_id, resolve_ambiguous=True)
    assert resolved.safe_to_retry is True
    retried = orch2.retry_run(run.run_id)
    assert retried.status == RunStatus.SUCCEEDED


def test_cancellation_idempotent_on_terminal_run(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path)
    spec = SimulationRunSpec(name="term-cancel", adapter_name="synthetic")
    run = orch.create_run(spec)
    orch.validate_run(run.run_id)
    final = orch.start_run(run.run_id)
    assert final.status == RunStatus.SUCCEEDED

    events_before = len(orch.get_run_events(run.run_id))
    orch.cancel_run(run.run_id, reason="Late cancel 1")
    orch.cancel_run(run.run_id, reason="Late cancel 2")

    after = orch.get_run(run.run_id)
    assert after.status == RunStatus.SUCCEEDED
    assert after.cancellation_requested is False
    assert len(orch.get_run_events(run.run_id)) == events_before


def test_idempotency_keys_replay_and_conflict(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path)
    spec = SimulationRunSpec(name="idem-sim", adapter_name="synthetic")
    run = orch.create_run(spec)
    orch.validate_run(run.run_id)

    r1 = orch.start_run(run.run_id, idempotency_key="op_start_1")
    r2 = orch.start_run(run.run_id, idempotency_key="op_start_1")
    assert r1.status == RunStatus.SUCCEEDED
    assert r2.status == RunStatus.SUCCEEDED
    assert len(orch.get_attempts(run.run_id)) == 1

    # Conflicting operation reusing same key must be rejected
    run2 = orch.create_run(spec)
    orch.validate_run(run2.run_id)
    with pytest.raises(IdempotencyConflictError):
        orch.start_run(run2.run_id, idempotency_key="op_start_1")


def test_v2_cli_worker_ownership_reconcile_and_doctor_commands(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state_dir = tmp_path / "state"
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(
        json.dumps(
            {
                "schema_version": "1.0.0",
                "name": "cli-v2-sim",
                "adapter_name": "synthetic",
                "parameters": [{"key": "mode", "value": "success"}],
            }
        ),
        encoding="utf-8",
    )

    assert cli_main(["doctor", "--concurrency", "--state-dir", str(state_dir), "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["schema_version"] == 5
    assert doc["concurrency"]["model"] == "multi-process-sqlite-leases"

    assert (
        cli_main(
            [
                "runs",
                "create",
                str(spec_path),
                "--run-id",
                "v2_run",
                "--state-dir",
                str(state_dir),
                "--json",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert cli_main(["runs", "validate", "v2_run", "--state-dir", str(state_dir), "--json"]) == 0
    capsys.readouterr()
    assert cli_main(["runs", "start", "v2_run", "--state-dir", str(state_dir), "--json"]) == 0
    capsys.readouterr()

    assert cli_main(["workers", "list", "--state-dir", str(state_dir), "--json"]) == 0
    workers_out = json.loads(capsys.readouterr().out)
    assert len(workers_out["workers"]) >= 1

    assert cli_main(["workers", "status", "--state-dir", str(state_dir), "--json"]) == 0
    capsys.readouterr()

    assert cli_main(["runs", "ownership", "v2_run", "--state-dir", str(state_dir), "--json"]) == 0
    own_out = json.loads(capsys.readouterr().out)
    assert own_out["lease"]["fencing_epoch"] == 1

    assert cli_main(["runs", "reconcile", "v2_run", "--state-dir", str(state_dir), "--json"]) == 0
    capsys.readouterr()

    assert cli_main(["runs", "recovery", "v2_run", "--state-dir", str(state_dir), "--json"]) == 0
    capsys.readouterr()
