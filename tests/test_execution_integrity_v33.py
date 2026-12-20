"""Execution integrity, admission-before-launch, reservation release, and trace tests (v0.3.3)."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

import pytest

from ueso import Orchestrator, RunResources, RunStatus
from ueso.errors import ComputeAdmissionRejectedError
from ueso.integrations import (
    ComputeDispatcherIntegration,
    WorkflowEngineIntegration,
    run_end_to_end_integration,
)

if TYPE_CHECKING:
    from pathlib import Path


def test_admission_precedes_solver_launch_and_blocks_on_rejection(tmp_path: Path) -> None:
    if not ComputeDispatcherIntegration.is_live_icd_available():
        pytest.skip("Requires .venv-ecosystem with icd")

    orch = Orchestrator(tmp_path)
    # Default RunResources needs 512 MB; cluster_capacity=(1, 256, 1) must reject admission
    with pytest.raises(ComputeAdmissionRejectedError, match="Insufficient capacity"):
        run_end_to_end_integration(
            orch,
            workflow_id="wf_reject",
            task_id="t1",
            cluster_capacity=(1, 256, 1),
        )

    # Verify NO solver execution occurred
    task_hash = hashlib.sha256(b"wf_reject:t1").hexdigest()[:14]
    run_id = f"wf_{task_hash}"
    run = orch.get_run(run_id)
    assert run.status == RunStatus.READY
    assert run.current_attempt == 0
    assert orch.get_attempts(run_id) == []
    assert orch.get_artifacts(run_id) == []


def test_icd_reservation_released_on_completion_and_failure(tmp_path: Path) -> None:
    if not ComputeDispatcherIntegration.is_live_icd_available():
        pytest.skip("Requires .venv-ecosystem with icd")

    from icd.contracts import ResourceRequest  # type: ignore[import-not-found]
    from icd.scheduler import Scheduler  # type: ignore[import-not-found]

    sched = Scheduler(capacity=ResourceRequest(cpu_cores=2, memory_mb=1024, slots=1))
    disp = ComputeDispatcherIntegration()

    # Run 1 succeeds -> reservation released -> Run 2 can reuse the exact same 1-slot scheduler
    orch = Orchestrator(tmp_path)
    r1 = run_end_to_end_integration(
        orch,
        workflow_id="wf_rel_1",
        task_id="t1",
        scheduler=sched,
    )
    assert r1.workflow_receipt.status == RunStatus.SUCCEEDED
    assert sched.ledger.used.cpu_cores == 0
    assert sched.ledger.used.memory_mb == 0

    r2 = run_end_to_end_integration(
        orch,
        workflow_id="wf_rel_2",
        task_id="t1",
        scheduler=sched,
    )
    assert r2.workflow_receipt.status == RunStatus.SUCCEEDED
    assert sched.ledger.used.cpu_cores == 0

    # Explicit failure release leaves 0 capacity leaked
    outcome, active_sched = disp.reserve_placement(
        "run_fail_rel",
        RunResources(cpu_cores=1, memory_mb=512, scratch_mb=512),
        scheduler=sched,
    )
    assert outcome.accepted is True
    assert sched.ledger.used.cpu_cores == 1
    disp.release_placement(active_sched, outcome.assignment_id, RunStatus.FAILED)
    assert sched.ledger.used.cpu_cores == 0


def test_two_workflows_contend_on_limited_shared_icd_capacity() -> None:
    if not ComputeDispatcherIntegration.is_live_icd_available():
        pytest.skip("Requires .venv-ecosystem with icd")

    from icd.contracts import ResourceRequest
    from icd.scheduler import Scheduler

    sched = Scheduler(capacity=ResourceRequest(cpu_cores=1, memory_mb=1024, slots=1))
    disp = ComputeDispatcherIntegration()
    res = RunResources(cpu_cores=1, memory_mb=512, scratch_mb=512)

    o1, s1 = disp.reserve_placement("wf_c1", res, scheduler=sched)
    assert o1.accepted is True
    assert s1 is sched

    # Second concurrent workflow requesting the same 1-slot capacity is rejected
    o2, s2 = disp.reserve_placement("wf_c2", res, scheduler=sched)
    assert o2.accepted is False
    assert s2 is None

    # After first releases, second can acquire
    disp.release_placement(s1, o1.assignment_id, RunStatus.SUCCEEDED)
    o2_retry, s2_retry = disp.reserve_placement("wf_c2_retry", res, scheduler=sched)
    assert o2_retry.accepted is True
    disp.release_placement(s2_retry, o2_retry.assignment_id, RunStatus.SUCCEEDED)
    assert sched.ledger.used.cpu_cores == 0


def test_structured_trace_ordering_and_machine_readable_evidence(tmp_path: Path) -> None:
    if not (
        WorkflowEngineIntegration.is_live_ewe_available()
        and ComputeDispatcherIntegration.is_live_icd_available()
    ):
        pytest.skip("Requires .venv-ecosystem with ewe, icd, ueab, and evve")

    orch = Orchestrator(tmp_path)
    report = run_end_to_end_integration(
        orch,
        workflow_id="wf_trace",
        task_id="step_trace",
    )
    assert [e.sequence_number for e in report.trace_events] == [1, 2, 3, 4, 5]
    assert [e.stage for e in report.trace_events] == [
        "workflow_accepted_and_validated",
        "compute_admission",
        "solver_execution_and_release",
        "artifact_exchange",
        "scientific_verification",
    ]
    serialized = json.dumps(report.to_dict(), sort_keys=True)
    assert "wf_trace" in serialized
    assert report.all_identifiers_consistent is True
