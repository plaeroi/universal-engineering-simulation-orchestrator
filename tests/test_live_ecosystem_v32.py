"""Live 5-component ecosystem integration tests (EWE, ICD, UESO, UEAB, EVVE)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ueso import Orchestrator, RunResources, RunStatus, SimulationRunSpec
from ueso.errors import PluginUnauthorizedError, ValidationError
from ueso.integrations import (
    ComputeDispatcherIntegration,
    EVVEIntegration,
    WorkflowEngineIntegration,
    WorkflowSubmissionRequest,
    run_end_to_end_integration,
)

if TYPE_CHECKING:
    from pathlib import Path


def test_live_ewe_workflow_execution_and_ueso_handoff(tmp_path: Path) -> None:
    if not WorkflowEngineIntegration.is_live_ewe_available():
        pytest.skip("Live ewe package not installed in this environment")

    orch = Orchestrator(tmp_path)
    wf = WorkflowEngineIntegration(orch)
    req = WorkflowSubmissionRequest(
        workflow_id="wf_live_ewe",
        task_id="node_1",
        plugin_id="org.ueso.reference-mock",
        spec_name="ewe-live-sim",
        parameters=(("seed_value", 11.0),),
        idempotency_key="live_ewe_k1",
    )
    receipt = wf.submit_and_run(req, execute=True)
    assert receipt.live_ewe_detected is True
    assert receipt.ewe_plan_id is not None
    assert receipt.ewe_state == "SUCCEEDED"
    assert receipt.status == RunStatus.SUCCEEDED

    # Duplicate submission with same key is idempotent
    receipt2 = wf.submit_and_run(req, execute=True)
    assert receipt2.run_id == receipt.run_id
    assert len(orch.get_attempts(receipt.run_id)) == 1


def test_external_process_plan_declares_real_side_effect(tmp_path: Path) -> None:
    pytest.importorskip("ewe")
    from ewe.registry.contracts import SideEffectClass
    from ewe.runtime.cache.store import is_cache_eligible

    request = WorkflowSubmissionRequest(
        workflow_id="wf_external",
        task_id="solve",
        plugin_id="local-process",
        spec_name="fixed",
    )
    compiled = WorkflowEngineIntegration(Orchestrator(tmp_path))._compile_ewe_plan(request)
    assert compiled is not None
    operation = compiled[0].nodes["solve"].operation
    assert operation.spec.side_effect == SideEffectClass.EXTERNAL_INTERACTION
    assert not is_cache_eligible(operation)


def test_missing_external_binding_rejects_legacy_ewe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("ewe")
    from ueso.integrations import adapters

    original = adapters._try_import
    monkeypatch.setattr(
        adapters,
        "_try_import",
        lambda name: None if name == "ewe.registry.external" else original(name),
    )
    orch = Orchestrator(tmp_path)
    request = WorkflowSubmissionRequest(
        workflow_id="wf_legacy", task_id="solve", plugin_id="synthetic", spec_name="fixed"
    )
    with pytest.raises(adapters.IntegrationUnavailableError, match="BoundExternalRegistry"):
        WorkflowEngineIntegration(orch).submit_and_run(request)


def test_failed_solver_cannot_complete_workflow(tmp_path: Path) -> None:
    pytest.importorskip("ewe")
    orch = Orchestrator(tmp_path)
    wf = WorkflowEngineIntegration(orch)
    request = WorkflowSubmissionRequest(
        workflow_id="wf_failed",
        task_id="solve",
        plugin_id="synthetic",
        spec_name="failure",
        parameters=(("mode", "fail"),),
        idempotency_key="failed_once",
    )
    for _ in range(2):
        receipt = wf.submit_and_run(request)
        assert receipt.status == RunStatus.FAILED
        assert receipt.ewe_state == "FAILED"
        assert len(orch.get_attempts(receipt.run_id)) == 1


def test_live_icd_scheduler_feasible_and_capacity_rejections() -> None:
    if not ComputeDispatcherIntegration.is_live_icd_available():
        pytest.skip("Live icd package not installed in this environment")

    disp = ComputeDispatcherIntegration()

    # Feasible placement
    ok = disp.request_placement(
        "run_ok",
        RunResources(cpu_cores=2, memory_mb=1024, scratch_mb=2048),
        cluster_capacity=(8, 16384, 8),
    )
    assert ok.live_icd_used is True
    assert ok.accepted is True
    assert ok.assignment_id == "icd_run_ok"

    # Insufficient CPU
    no_cpu = disp.request_placement(
        "run_nocpu",
        RunResources(cpu_cores=32, memory_mb=1024, scratch_mb=2048),
        cluster_capacity=(8, 16384, 8),
    )
    assert no_cpu.live_icd_used is True
    assert no_cpu.accepted is False
    assert "Insufficient capacity" in no_cpu.reason

    # Insufficient memory
    no_mem = disp.request_placement(
        "run_nomem",
        RunResources(cpu_cores=2, memory_mb=65536, scratch_mb=2048),
        cluster_capacity=(8, 16384, 8),
    )
    assert no_mem.live_icd_used is True
    assert no_mem.accepted is False


def test_live_five_component_end_to_end_workflow(tmp_path: Path) -> None:
    if not (
        WorkflowEngineIntegration.is_live_ewe_available()
        and ComputeDispatcherIntegration.is_live_icd_available()
    ):
        pytest.skip("Requires .venv-ecosystem with ewe, icd, ueab, and evve")

    orch = Orchestrator(tmp_path)
    report = run_end_to_end_integration(
        orch,
        workflow_id="wf_five_comp",
        task_id="step_1",
    )
    assert report.all_identifiers_consistent is True
    assert report.workflow_receipt.live_ewe_detected is True
    assert report.workflow_receipt.status == RunStatus.SUCCEEDED
    assert report.placement_outcome.live_icd_used is True
    assert report.placement_outcome.accepted is True
    assert all(r.live_ueab_used for r in report.artifact_exchange_receipts)
    assert report.evve_outcome.live_evve_used is True
    assert report.evve_outcome.evve_verdict.upper() == "PASS"
    assert {"ueso.orchestrator", "ewe", "icd", "ueab", "evve"}.issubset(set(report.real_components))
    assert len(report.stage_latencies_ms) >= 5

    # EVVE scientific FAIL does not overwrite UESO SUCCEEDED
    evve_fail = EVVEIntegration().verify_numeric_output(
        orch,
        report.workflow_receipt.run_id,
        observed_values=(1.0, 2.0, 50.0),
        reference_values=(1.0, 2.0, 3.0),
    )
    assert evve_fail.evve_verdict.upper() == "FAIL"
    assert orch.get_run(report.workflow_receipt.run_id).status == RunStatus.SUCCEEDED


def test_cross_boundary_security_and_invalid_inputs(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path)
    wf = WorkflowEngineIntegration(orch)

    # Empty workflow_id rejected
    with pytest.raises(ValidationError):
        wf.submit_and_run(
            WorkflowSubmissionRequest(
                workflow_id="",
                task_id="t1",
                plugin_id="org.ueso.reference-mock",
                spec_name="bad",
            )
        )

    # Connecting EWE/ICD cannot bypass UESO default-deny plugin authorization
    with pytest.raises(PluginUnauthorizedError):
        orch.plugins.resolve_for_execution("org.ueso.openfoam")

    spec = SimulationRunSpec(name="unauth-openfoam", adapter_name="org.ueso.openfoam")
    run = orch.create_run(spec)
    validated = orch.validate_run(run.run_id)
    assert validated.status == RunStatus.UNSUPPORTED
