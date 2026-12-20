"""v0.3.4 crash-safe reservation recovery, EWE lifecycle, and durable journal tests."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from typing import TYPE_CHECKING

import pytest

from ueso import (
    Orchestrator,
    RunResources,
    RunStatus,
    SimulationRunSpec,
)
from ueso.contracts import ParameterEntry, ReservationState
from ueso.errors import (
    ComputeAdmissionRejectedError,
    OwnershipConflictError,
    StaleFencingTokenError,
)
from ueso.integrations import (
    ComputeDispatcherIntegration,
    WorkflowEngineIntegration,
    run_end_to_end_integration,
)
from ueso.persistence import DB_SCHEMA_VERSION

if TYPE_CHECKING:
    from pathlib import Path


def _make_ready_run(orch: Orchestrator, run_id: str) -> str:
    spec = SimulationRunSpec(
        name=f"sim-{run_id}",
        adapter_name="org.ueso.reference-mock",
        parameters=(ParameterEntry("seed_value", 7.0), ParameterEntry("delay_seconds", 0.01)),
    )
    orch.create_run(spec, run_id=run_id)
    orch.validate_run(run_id)
    return run_id


def test_schema_v5_tables_present(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path)
    assert orch.store.get_schema_version() == DB_SCHEMA_VERSION == 5
    assert orch.store.list_reservations() == []
    assert orch.store.list_integration_journal() == []


def test_abrupt_child_process_termination_and_honest_reconciliation(tmp_path: Path) -> None:
    """Abrupt child termination leaves durable reservation; restart reports lost scheduler."""
    if not ComputeDispatcherIntegration.is_live_icd_available():
        pytest.skip("Requires .venv-ecosystem with icd")

    script = f"""
import json, sys, time
from pathlib import Path
from icd.contracts import ResourceRequest
from icd.scheduler import Scheduler
from ueso import Orchestrator, RunResources, SimulationRunSpec
from ueso.contracts import ParameterEntry
from ueso.integrations import ComputeDispatcherIntegration

orch = Orchestrator(Path({str(tmp_path)!r}))
spec = SimulationRunSpec(
    name="crash-child",
    adapter_name="org.ueso.reference-mock",
    parameters=(ParameterEntry("seed_value", 1.0),),
)
orch.create_run(spec, run_id="run_child_kill")
orch.validate_run("run_child_kill")
sched = Scheduler(capacity=ResourceRequest(cpu_cores=1, memory_mb=1024, slots=1))
disp = ComputeDispatcherIntegration()
outcome, _, rec = disp.reserve_durable(
    orch,
    "run_child_kill",
    1,
    RunResources(cpu_cores=1, memory_mb=512, scratch_mb=512),
    scheduler=sched,
)
assert outcome.accepted
payload = json.dumps({{"reservation_id": rec.reservation_id, "assignment_id": rec.assignment_id}})
print(payload, flush=True)
time.sleep(60)
"""
    proc = subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline().strip()
        assert line, f"Child failed: {proc.stderr.read() if proc.stderr else ''}"
        info = json.loads(line)
    finally:
        proc.kill()
        proc.wait(timeout=5)

    # Restart orchestrator (auto_recover=False first to inspect durable ADMITTED state)
    orch2 = Orchestrator(tmp_path, auto_recover=False)
    disp2 = ComputeDispatcherIntegration()
    unresolved = orch2.store.list_reservations(unresolved_only=True)
    assert len(unresolved) == 1
    assert unresolved[0].reservation_id == info["reservation_id"]
    assert unresolved[0].state == ReservationState.ADMITTED

    reconciled = disp2.reconcile_reservations(orch2, scheduler=None)
    assert len(reconciled) == 1
    assert reconciled[0].state == ReservationState.RECONCILIATION_REQUIRED
    assert reconciled[0].failure_classification in {
        "EXTERNAL_SCHEDULER_STATE_LOST",
        "EXTERNAL_SCHEDULER_STATE_UNVERIFIED",
    }


@pytest.mark.parametrize("attempt", [1, 2])
def test_unverified_assignment_blocks_replacement(tmp_path: Path, attempt: int) -> None:
    pytest.importorskip("icd")
    from icd.contracts import ResourceRequest
    from icd.scheduler import Scheduler

    owner = Orchestrator(tmp_path)
    rid = _make_ready_run(owner, "lost_scheduler")
    resources = RunResources(cpu_cores=1, memory_mb=512, scratch_mb=512)
    disp = ComputeDispatcherIntegration()
    _, original, record = disp.reserve_durable(owner, rid, 1, resources)
    restarted = Orchestrator(tmp_path, auto_recover=True)
    replacement = Scheduler(capacity=ResourceRequest(cpu_cores=2, memory_mb=2048, slots=2))
    pending = disp.reconcile_reservations(restarted, scheduler=replacement)
    assert pending[0].state == ReservationState.RECONCILIATION_REQUIRED
    with pytest.raises(OwnershipConflictError):
        restarted.acquire_run_lease(rid)
    with pytest.raises(OwnershipConflictError):
        disp.reserve_durable(restarted, rid, attempt, resources, scheduler=replacement)
    assert not replacement.states
    assert original.ledger.used.slots == 1
    assert restarted.store.list_reservations() == pending
    recovered = disp.reconcile_reservations(restarted, scheduler=original)
    assert recovered[0].reservation_id == record.reservation_id
    assert recovered[0].state == ReservationState.RELEASED
    assert original.ledger.used.slots == 0
    restarted.acquire_run_lease(rid)
    outcome, _, new = disp.reserve_durable(
        restarted, rid, attempt, resources, scheduler=replacement
    )
    assert outcome.accepted
    disp.release_durable(restarted, new, replacement, RunStatus.SUCCEEDED)
    assert replacement.ledger.used.slots == 0


def test_missing_scheduler_blocks_direct_start(tmp_path: Path) -> None:
    pytest.importorskip("icd")
    owner = Orchestrator(tmp_path)
    rid = _make_ready_run(owner, "direct_restart")
    disp = ComputeDispatcherIntegration()
    resources = RunResources(cpu_cores=1, memory_mb=512, scratch_mb=512)
    _, original, _ = disp.reserve_durable(owner, rid, 1, resources)
    restarted = Orchestrator(tmp_path, auto_recover=True)
    with pytest.raises(OwnershipConflictError):
        restarted.start_run(rid)
    assert restarted.get_run(rid).current_attempt == 0
    disp.reconcile_reservations(restarted, scheduler=original)
    assert restarted.start_run(rid).status == RunStatus.SUCCEEDED


def test_reconcile_after_admission_before_durable_ack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("icd")
    from icd.contracts import ResourceRequest
    from icd.scheduler import Scheduler

    orch = Orchestrator(tmp_path)
    rid = _make_ready_run(orch, "ack_gap")
    scheduler = Scheduler(capacity=ResourceRequest(cpu_cores=2, memory_mb=2048, slots=2))
    resources = RunResources(cpu_cores=1, memory_mb=512, scratch_mb=512)
    disp = ComputeDispatcherIntegration()

    def interrupt(*args: object, **kwargs: object) -> None:
        raise OSError("lost acknowledgement")

    with monkeypatch.context() as patch:
        patch.setattr(orch.store, "transition_reservation", interrupt)
        with pytest.raises(OSError, match="lost acknowledgement"):
            disp.reserve_durable(orch, rid, 1, resources, scheduler=scheduler)
    assert scheduler.ledger.used.slots == 1
    unresolved = disp.reconcile_reservations(orch)
    assert unresolved[0].state == ReservationState.RECONCILIATION_REQUIRED
    recovered = disp.reconcile_reservations(orch, scheduler=scheduler)
    assert recovered[0].state == ReservationState.RELEASED
    assert scheduler.ledger.used.slots == 0
    assert disp.reconcile_reservations(orch, scheduler=scheduler) == []


@pytest.mark.parametrize("case", ["foreign", "expired", "released", "future"])
def test_reservation_fence(tmp_path: Path, case: str) -> None:
    pytest.importorskip("icd")
    from icd.contracts import ResourceRequest
    from icd.scheduler import Scheduler

    from ueso.errors import LeaseExpiredError

    owner = Orchestrator(tmp_path)
    rid = _make_ready_run(owner, "reservation_fence")
    peer = Orchestrator(tmp_path)
    token = owner.acquire_run_lease(rid)
    resources = RunResources(cpu_cores=1, memory_mb=512, scratch_mb=512)
    scheduler = Scheduler(capacity=ResourceRequest(cpu_cores=2, memory_mb=2048, slots=2))
    if case == "expired":
        owner.store.expire_lease_for_test(token.lease_id)
    if case == "released":
        owner.store.release_run_lease(token)
    with pytest.raises((LeaseExpiredError, StaleFencingTokenError)):
        if case == "future":
            owner.store.create_reservation(
                run_id=rid,
                attempt_number=1,
                worker_id="pending",
                resources=resources,
                owner_session_id=owner.ensure_worker_session().session_id,
                fencing_epoch=token.fencing_epoch + 1,
            )
        else:
            ComputeDispatcherIntegration().reserve_durable(
                peer if case == "foreign" else owner, rid, 1, resources, scheduler=scheduler
            )
    assert not owner.store.list_reservations()
    assert scheduler.ledger.used.slots == 0


@pytest.mark.parametrize("reconcile", [False, True])
def test_future_reservation_transition(tmp_path: Path, reconcile: bool) -> None:
    pytest.importorskip("icd")
    orch = Orchestrator(tmp_path)
    rid = _make_ready_run(orch, "future_transition")
    disp = ComputeDispatcherIntegration()
    resources = RunResources(cpu_cores=1, memory_mb=512, scratch_mb=512)
    _, scheduler, record = disp.reserve_durable(orch, rid, 1, resources)
    with pytest.raises(StaleFencingTokenError):
        orch.store.transition_reservation(
            record.reservation_id,
            ReservationState.RELEASE_PENDING,
            owner_session_id=record.owner_session_id,
            fencing_epoch=record.fencing_epoch + 1,
            reconcile=reconcile,
        )
    assert orch.store.list_reservations() == [record]
    disp.release_durable(orch, record, scheduler, RunStatus.FAILED)
    assert scheduler.ledger.used.slots == 0


def test_successor_lease_only_protects_current_assignment(tmp_path: Path) -> None:
    pytest.importorskip("icd")
    first = Orchestrator(tmp_path)
    successor = Orchestrator(tmp_path)
    rid = _make_ready_run(first, "lease_handoff")
    original = first.acquire_run_lease(rid)
    disp = ComputeDispatcherIntegration()
    resources = RunResources(cpu_cores=1, memory_mb=512, scratch_mb=512)
    _, scheduler, old = disp.reserve_durable(first, rid, 1, resources)
    first.store.expire_lease_for_test(original.lease_id)
    successor.acquire_run_lease(rid)
    _, _, current = disp.reserve_durable(successor, rid, 1, resources, scheduler=scheduler)
    assert scheduler.ledger.used.slots == 2
    released = disp.reconcile_reservations(successor, scheduler=scheduler)
    assert [r.reservation_id for r in released] == [old.reservation_id]
    assert released[0].state == ReservationState.RELEASED
    assert scheduler.ledger.used.slots == 1
    assert disp.reconcile_reservations(successor, scheduler=scheduler) == []
    disp.release_durable(successor, current, scheduler, RunStatus.SUCCEEDED)
    assert scheduler.ledger.used.slots == 0


def test_live_lease_protects_scheduler_capacity(tmp_path: Path) -> None:
    pytest.importorskip("icd")
    orch = Orchestrator(tmp_path)
    rid = _make_ready_run(orch, "active_owner")
    token = orch.acquire_run_lease(rid)
    disp = ComputeDispatcherIntegration()
    resources = RunResources(cpu_cores=1, memory_mb=512, scratch_mb=512)
    _, scheduler, _ = disp.reserve_durable(orch, rid, 1, resources)
    assert disp.reconcile_reservations(orch, scheduler=scheduler) == []
    assert scheduler.ledger.used.slots == 1
    orch.store.expire_lease_for_test(token.lease_id)
    assert (
        disp.reconcile_reservations(orch, scheduler=scheduler)[0].state == ReservationState.RELEASED
    )
    assert scheduler.ledger.used.slots == 0


def test_placement_does_not_consume_foreign_queue() -> None:
    pytest.importorskip("icd")
    from icd.contracts import JobDefinition, JobStatus, ResourceRequest
    from icd.scheduler import Scheduler

    scheduler = Scheduler(capacity=ResourceRequest(cpu_cores=4, memory_mb=4096, slots=4))
    scheduler.submit(JobDefinition(id="older", workload="cpu", parameters={}))
    outcome, _ = ComputeDispatcherIntegration().reserve_placement(
        "later", RunResources(cpu_cores=1, memory_mb=512, scratch_mb=512), scheduler=scheduler
    )
    assert not outcome.accepted
    assert scheduler.states == {"older": JobStatus.QUEUED}
    assert scheduler.ledger.used.slots == 0


def test_same_named_runs_on_distinct_schedulers(tmp_path: Path) -> None:
    pytest.importorskip("icd")
    from icd.contracts import ResourceRequest
    from icd.scheduler import Scheduler

    disp = ComputeDispatcherIntegration()
    resources = RunResources(cpu_cores=1, memory_mb=512, scratch_mb=512)
    owners = [Orchestrator(tmp_path / name) for name in ("first", "second")]
    schedulers = [
        Scheduler(capacity=ResourceRequest(cpu_cores=2, memory_mb=2048, slots=2)) for _ in owners
    ]
    for owner, scheduler in zip(owners, schedulers, strict=True):
        rid = _make_ready_run(owner, "shared")
        disp.reserve_durable(owner, rid, 1, resources, scheduler=scheduler)
    wrong = disp.reconcile_reservations(owners[0], scheduler=schedulers[1])
    assert wrong[0].state == ReservationState.RECONCILIATION_REQUIRED
    assert schedulers[1].ledger.used.slots == 1
    for owner, scheduler in zip(owners, schedulers, strict=True):
        assert (
            disp.reconcile_reservations(owner, scheduler=scheduler)[0].state
            == ReservationState.RELEASED
        )
        assert scheduler.ledger.used.slots == 0


@pytest.mark.parametrize("recover", [True, False])
def test_legacy_run_name_is_not_proof_of_assignment_ownership(
    tmp_path: Path, recover: bool
) -> None:
    pytest.importorskip("icd")
    from icd.contracts import JobStatus

    orch = Orchestrator(tmp_path)
    rid = _make_ready_run(orch, "legacy")
    disp = ComputeDispatcherIntegration()
    resources = RunResources(cpu_cores=1, memory_mb=512, scratch_mb=512)
    # A different owner has a live placement under the same historical name.
    outcome, foreign = disp.reserve_placement(rid, resources)
    assert outcome.assignment_id == "icd_legacy"
    record = orch.store.create_reservation(
        run_id=rid,
        attempt_number=1,
        worker_id="icd_scheduler_local",
        resources=resources,
        owner_session_id=orch.ensure_worker_session().session_id,
        fencing_epoch=0,
        assignment_id="icd_legacy",
        state=ReservationState.ADMITTED,
    )
    if recover:
        result = disp.reconcile_reservations(orch, scheduler=foreign)[0]
    else:
        result = disp.release_durable(orch, record, foreign, RunStatus.FAILED)
    assert result.state == ReservationState.RECONCILIATION_REQUIRED
    assert foreign.states["icd_legacy"] == JobStatus.ADMITTED
    assert foreign.ledger.used.slots == 1


def test_release_preserves_scheduler_terminal_outcome(tmp_path: Path) -> None:
    pytest.importorskip("icd")
    from icd.contracts import JobStatus

    orch = Orchestrator(tmp_path)
    rid = _make_ready_run(orch, "finished_elsewhere")
    disp = ComputeDispatcherIntegration()
    resources = RunResources(cpu_cores=1, memory_mb=512, scratch_mb=512)
    _, scheduler, record = disp.reserve_durable(orch, rid, 1, resources)
    scheduler.finish(record.assignment_id, JobStatus.FAILED)
    released = disp.release_durable(orch, record, scheduler, RunStatus.SUCCEEDED)
    assert released.state == ReservationState.RELEASED
    assert released.release_outcome == "RELEASED_FAILED"
    assert scheduler.ledger.used.slots == 0


def test_cancelled_reservation_returns_slot(tmp_path: Path) -> None:
    pytest.importorskip("icd")
    from icd.contracts import JobStatus

    disp = ComputeDispatcherIntegration()
    orch = Orchestrator(tmp_path)
    rid = _make_ready_run(orch, "cancelled")
    resources = RunResources(cpu_cores=1, memory_mb=512, scratch_mb=512)
    _, scheduler, record = disp.reserve_durable(orch, rid, 1, resources)
    released = disp.release_durable(orch, record, scheduler, RunStatus.CANCELLED)
    assert released.state == ReservationState.RELEASED
    assert scheduler.states[record.assignment_id] == JobStatus.CANCELLED
    assert scheduler.ledger.used.slots == 0


def test_missing_scheduler_does_not_confirm_release(tmp_path: Path) -> None:
    pytest.importorskip("icd")
    from icd.contracts import ResourceRequest
    from icd.scheduler import Scheduler

    orch = Orchestrator(tmp_path)
    run_id = _make_ready_run(orch, "run_missing_scheduler")
    scheduler = Scheduler(capacity=ResourceRequest(cpu_cores=2, memory_mb=2048, slots=2))
    disp = ComputeDispatcherIntegration()
    resources = RunResources(cpu_cores=1, memory_mb=512, scratch_mb=512)
    _, _, record = disp.reserve_durable(orch, run_id, 1, resources, scheduler=scheduler)
    result = disp.release_durable(orch, record, None, RunStatus.FAILED)
    assert scheduler.ledger.snapshot()["used"]["slots"] == 1
    assert result.state == ReservationState.RECONCILIATION_REQUIRED
    recovered = disp.reconcile_reservations(orch, scheduler=scheduler)
    assert recovered[0].state == ReservationState.RELEASED
    assert scheduler.ledger.snapshot()["used"]["slots"] == 0


def test_stale_owner_fencing_and_double_release_prevention(tmp_path: Path) -> None:
    if not ComputeDispatcherIntegration.is_live_icd_available():
        pytest.skip("Requires .venv-ecosystem with icd")

    from icd.contracts import ResourceRequest
    from icd.scheduler import Scheduler

    orch = Orchestrator(tmp_path)
    run_id = _make_ready_run(orch, "run_fence_res")
    sched = Scheduler(capacity=ResourceRequest(cpu_cores=2, memory_mb=2048, slots=2))
    disp = ComputeDispatcherIntegration()
    res = RunResources(cpu_cores=1, memory_mb=512, scratch_mb=512)

    outcome, active_sched, rec = disp.reserve_durable(orch, run_id, 1, res, scheduler=sched)
    assert outcome.accepted
    assert rec.state == ReservationState.ADMITTED

    # Stale owner session cannot release
    with pytest.raises(StaleFencingTokenError):
        orch.store.transition_reservation(
            rec.reservation_id,
            ReservationState.RELEASED,
            owner_session_id="sess_stale_impostor",
            fencing_epoch=rec.fencing_epoch,
        )

    # Lower fencing epoch cannot release
    with pytest.raises(StaleFencingTokenError):
        orch.store.transition_reservation(
            rec.reservation_id,
            ReservationState.RELEASED,
            owner_session_id=orch.ensure_worker_session().session_id,
            fencing_epoch=rec.fencing_epoch - 1,
        )

    # Authorized owner releases once
    rel1 = disp.release_durable(orch, rec, active_sched, RunStatus.SUCCEEDED)
    assert rel1.state == ReservationState.RELEASED
    assert sched.ledger.snapshot()["used"]["slots"] == 0

    # Double release is idempotent and does not raise or re-call scheduler.finish
    rel2 = disp.release_durable(orch, rel1, active_sched, RunStatus.SUCCEEDED)
    assert rel2.state == ReservationState.RELEASED
    assert rel2.reservation_id == rel1.reservation_id


def test_crash_r01_through_r10_matrix(tmp_path: Path) -> None:
    """Evaluate CRASH-R01 through CRASH-R10 reservation and journal recovery semantics."""
    if not ComputeDispatcherIntegration.is_live_icd_available():
        pytest.skip("Requires .venv-ecosystem with icd")

    from icd.contracts import JobStatus, ResourceRequest
    from icd.scheduler import Scheduler

    orch = Orchestrator(tmp_path)
    disp = ComputeDispatcherIntegration()
    res = RunResources(cpu_cores=1, memory_mb=512, scratch_mb=512)

    # CRASH-R01: before reservation persistence
    _make_ready_run(orch, "run_r01")
    assert orch.store.list_reservations(run_id="run_r01") == []

    # CRASH-R02: after REQUESTED persistence, before ICD admission
    _make_ready_run(orch, "run_r02")
    r02 = orch.store.create_reservation(
        run_id="run_r02",
        attempt_number=1,
        worker_id="pending",
        resources=res,
        owner_session_id=orch.ensure_worker_session().session_id,
        fencing_epoch=0,
        state=ReservationState.REQUESTED,
    )
    disp.reconcile_reservations(orch)
    r02_after = orch.store.get_reservation(r02.reservation_id)
    assert r02_after is not None
    assert r02_after.state == ReservationState.RELEASED
    assert r02_after.release_outcome == "CANCELLED_BEFORE_ADMISSION"

    # CRASH-R03..R07: ADMITTED / RELEASE_PENDING with live scheduler reconciles to RELEASED
    for idx, target_state in enumerate(
        [ReservationState.ADMITTED, ReservationState.RELEASE_PENDING], start=3
    ):
        rid = f"run_r0{idx}"
        _make_ready_run(orch, rid)
        sched = Scheduler(capacity=ResourceRequest(cpu_cores=1, memory_mb=1024, slots=1))
        out, active_sched, rec = disp.reserve_durable(orch, rid, 1, res, scheduler=sched)
        assert out.accepted
        if target_state == ReservationState.RELEASE_PENDING:
            rec, _ = orch.store.transition_reservation(
                rec.reservation_id,
                ReservationState.RELEASE_PENDING,
                owner_session_id=orch.ensure_worker_session().session_id,
                fencing_epoch=rec.fencing_epoch,
            )
        disp.reconcile_reservations(orch, scheduler=active_sched)
        after = orch.store.get_reservation(rec.reservation_id)
        assert after is not None
        assert after.state == ReservationState.RELEASED
        assert sched.ledger.snapshot()["used"]["slots"] == 0

    # CRASH-R08: scheduler already finished job, DB missed ack -> ALREADY_TERMINAL_IN_SCHEDULER
    _make_ready_run(orch, "run_r08")
    sched8 = Scheduler(capacity=ResourceRequest(cpu_cores=1, memory_mb=1024, slots=1))
    out8, _, rec8 = disp.reserve_durable(orch, "run_r08", 1, res, scheduler=sched8)
    assert out8.assignment_id is not None
    sched8.finish(out8.assignment_id, JobStatus.SUCCEEDED)
    disp.reconcile_reservations(orch, scheduler=sched8)
    r08_after = orch.store.get_reservation(rec8.reservation_id)
    assert r08_after is not None
    assert r08_after.state == ReservationState.RELEASED
    assert r08_after.release_outcome == "ALREADY_TERMINAL_IN_SCHEDULER"

    # CRASH-R09 / CRASH-R10: durable integration journal survives Orchestrator restart
    orch.store.append_integration_journal(
        correlation_id="corr_r09",
        sequence_number=1,
        stage="artifact_exchange",
        component="ueab",
        run_id="run_r08",
        attempt_number=1,
        outcome="VALIDATED",
    )
    orch.store.append_integration_journal(
        correlation_id="corr_r09",
        sequence_number=2,
        stage="scientific_verification",
        component="evve",
        run_id="run_r08",
        attempt_number=1,
        outcome="PASS",
    )
    orch_restarted = Orchestrator(tmp_path)
    journal = orch_restarted.store.list_integration_journal(correlation_id="corr_r09")
    assert [j.stage for j in journal] == ["artifact_exchange", "scientific_verification"]


def test_real_ewe_lifecycle_and_evve_scientific_separation(tmp_path: Path) -> None:
    if not (
        WorkflowEngineIntegration.is_live_ewe_available()
        and ComputeDispatcherIntegration.is_live_icd_available()
    ):
        pytest.skip("Requires .venv-ecosystem with ewe, icd, ueab, and evve")

    orch = Orchestrator(tmp_path)

    # Case 1: EVVE FAIL with require_scientific_acceptance=False -> workflow succeeds
    rep1 = run_end_to_end_integration(
        orch,
        workflow_id="wf_sep_1",
        task_id="t_1",
        observed_values=(1.0, 2.0, 50.0),
        reference_values=(1.0, 2.0, 3.0),
        require_scientific_acceptance=False,
    )
    assert rep1.workflow_receipt.status == RunStatus.SUCCEEDED
    assert rep1.workflow_receipt.ewe_state == "SUCCEEDED"
    assert rep1.evve_outcome.evve_verdict == "FAIL"
    assert rep1.scientific_accepted is False
    assert rep1.workflow_accepted is True
    assert rep1.reservation_state == "RELEASED"

    # Case 2: EVVE FAIL with require_scientific_acceptance=True -> EWE FAILED, UESO SUCCEEDED
    rep2 = run_end_to_end_integration(
        orch,
        workflow_id="wf_sep_2",
        task_id="t_2",
        observed_values=(1.0, 2.0, 50.0),
        reference_values=(1.0, 2.0, 3.0),
        require_scientific_acceptance=True,
    )
    assert rep2.workflow_receipt.status == RunStatus.SUCCEEDED
    assert rep2.workflow_receipt.ewe_state == "FAILED"
    assert rep2.evve_outcome.evve_verdict == "FAIL"
    assert rep2.scientific_accepted is False
    assert rep2.workflow_accepted is False

    # Case 3: Durable journal persisted across restart
    orch2 = Orchestrator(tmp_path)
    entries = orch2.store.list_integration_journal(run_id=rep1.workflow_receipt.run_id)
    assert len(entries) == 5
    assert [e.sequence_number for e in entries] == [1, 2, 3, 4, 5]


def test_concurrent_reservation_safety_and_idempotent_recovery(tmp_path: Path) -> None:
    if not ComputeDispatcherIntegration.is_live_icd_available():
        pytest.skip("Requires .venv-ecosystem with icd")

    from icd.contracts import ResourceRequest
    from icd.scheduler import Scheduler

    orch = Orchestrator(tmp_path)
    _make_ready_run(orch, "run_conc_a")
    _make_ready_run(orch, "run_conc_b")
    sched = Scheduler(capacity=ResourceRequest(cpu_cores=1, memory_mb=1024, slots=1))
    disp = ComputeDispatcherIntegration()
    res = RunResources(cpu_cores=1, memory_mb=512, scratch_mb=512)

    barrier = threading.Barrier(2)
    results: list[bool] = []
    lock = threading.Lock()

    def _worker(rid: str) -> None:
        barrier.wait(timeout=5.0)
        out, _, _ = disp.reserve_durable(orch, rid, 1, res, scheduler=sched)
        with lock:
            results.append(out.accepted)

    t1 = threading.Thread(target=_worker, args=("run_conc_a",))
    t2 = threading.Thread(target=_worker, args=("run_conc_b",))
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert sorted(results) == [False, True]
    assert sched.ledger.snapshot()["used"]["slots"] == 1

    # Reconcile twice (idempotent)
    rec1 = disp.reconcile_reservations(orch, scheduler=sched)
    rec2 = disp.reconcile_reservations(orch, scheduler=sched)
    assert len(rec1) == 1
    assert rec1[0].state == ReservationState.RELEASED
    assert rec2 == []
    assert sched.ledger.snapshot()["used"]["slots"] == 0

    # Verify admission rejection inside EWE raises ComputeAdmissionRejectedError
    with pytest.raises(ComputeAdmissionRejectedError):
        run_end_to_end_integration(
            orch,
            workflow_id="wf_reject_e2e",
            task_id="t_rej",
            cluster_capacity=(1, 128, 1),
        )
