"""End-to-end ecosystem integration tests (real EVVE & UEAB when present, EWE/ICD boundaries)."""

from __future__ import annotations

from pathlib import Path

import pytest

from ueso import Orchestrator, RunResources, RunStatus, SimulationRunSpec
from ueso.errors import ArtifactError, ValidationError
from ueso.integrations import (
    ArtifactBridgeIntegration,
    ComputeDispatcherIntegration,
    ComputePlacementOutcome,
    EVVEIntegration,
    IntegrationUnavailableError,
    WorkflowEngineIntegration,
    WorkflowSubmissionRequest,
    run_end_to_end_integration,
)


class _LocalMockPlacementProvider:
    def place(self, run_id: str, resources: RunResources) -> ComputePlacementOutcome:
        return ComputePlacementOutcome(
            run_id=run_id,
            worker_id="mock_local_worker",
            accepted=True,
            cpu_cores=resources.cpu_cores,
            memory_mb=resources.memory_mb,
            reason="Mock placement double used when icd/pydantic unavailable",
            live_icd_used=False,
        )


def test_workflow_engine_idempotent_submission_and_conflict(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path)
    wf = WorkflowEngineIntegration(orch)

    req = WorkflowSubmissionRequest(
        workflow_id="wf_demo",
        task_id="task_1",
        plugin_id="org.ueso.reference-mock",
        spec_name="wf-sim",
        parameters=(("seed_value", 5.0),),
        idempotency_key="wf_key_1",
    )
    r1 = wf.submit_and_run(req, execute=True)
    r2 = wf.submit_and_run(req, execute=True)
    assert r1.run_id == r2.run_id
    assert r1.status == RunStatus.SUCCEEDED
    assert len(orch.get_attempts(r1.run_id)) == 1

    # Conflicting spec for same workflow_id:task_id rejected
    bad_req = WorkflowSubmissionRequest(
        workflow_id="wf_demo",
        task_id="task_1",
        plugin_id="org.ueso.reference-mock",
        spec_name="wf-sim-different",
        parameters=(("seed_value", 9.0),),
    )
    with pytest.raises(ValidationError, match="conflicts"):
        wf.submit_and_run(bad_req, execute=False)


def test_compute_dispatcher_unavailable_and_fallback(tmp_path: Path) -> None:
    disp = ComputeDispatcherIntegration()
    res = RunResources(cpu_cores=2, memory_mb=1024, scratch_mb=2048)
    if not disp.is_live_icd_available():
        with pytest.raises(IntegrationUnavailableError):
            disp.request_placement("run_x", res)
    placed = disp.request_placement("run_x", res, fallback_provider=_LocalMockPlacementProvider())
    assert placed.accepted is True
    assert placed.cpu_cores == 2


def test_real_ueab_and_evve_end_to_end_workflow(tmp_path: Path) -> None:
    pytest.importorskip("evve")
    pytest.importorskip("ueab")

    orch = Orchestrator(tmp_path)
    report = run_end_to_end_integration(
        orch,
        workflow_id="wf_e2e_v31",
        task_id="step_verify",
        placement_fallback=_LocalMockPlacementProvider(),
    )
    assert report.all_identifiers_consistent is True
    assert report.workflow_receipt.status == RunStatus.SUCCEEDED
    assert report.evve_outcome.live_evve_used is True
    assert report.evve_outcome.evve_verdict.upper() == "PASS"
    assert all(r.live_ueab_used for r in report.artifact_exchange_receipts)
    assert "evve" in report.real_components
    assert "ueab" in report.real_components

    # Verify separation of execution success vs EVVE scientific FAIL
    evve_fail = EVVEIntegration().verify_numeric_output(
        orch,
        report.workflow_receipt.run_id,
        observed_values=(1.0, 2.0, 999.0),
        reference_values=(1.0, 2.0, 3.0),
        relative_tolerance=1e-6,
    )
    assert evve_fail.orchestration_status == RunStatus.SUCCEEDED
    assert evve_fail.evve_verdict.upper() == "FAIL"


def test_artifact_bridge_rejects_tampered_file(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path)
    spec = SimulationRunSpec(name="tamper-test", adapter_name="org.ueso.reference-mock")
    run = orch.create_run(spec)
    orch.validate_run(run.run_id)
    orch.start_run(run.run_id)

    # Tamper with collected artifact on disk
    art_path = Path(run.workspace_path) / "mock_solver_output.json"
    art_path.write_text('{"tampered": true}\n', encoding="utf-8")

    with pytest.raises(ArtifactError, match="SHA-256 mismatch"):
        ArtifactBridgeIntegration().exchange_run_artifacts(orch, run.run_id)
