"""v0.3.5 1D viscous Burgers numerical verification and 5-component scientific workflow tests."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

from ueso import (
    ExecutionAuthorization,
    Orchestrator,
    RunStatus,
    SimulationRunSpec,
)
from ueso.adapters.local_process import AllowedCommandTemplate, RestrictedLocalProcessAdapter
from ueso.adapters.registry import AdapterRegistry
from ueso.contracts import ParameterEntry
from ueso.errors import PluginUnauthorizedError
from ueso.integrations import (
    ComputeDispatcherIntegration,
    WorkflowEngineIntegration,
    run_scientific_burgers_workflow,
)
from ueso.solvers.burgers_1d import (
    BurgersConfig,
    exact_solution,
    run_refinement_study,
    solve_burgers_1d,
)


def _has_numpy() -> bool:
    try:
        import numpy  # noqa: F401
    except ImportError:
        return False
    return True


def _make_authorized_burgers_orchestrator(base_dir: Path) -> Orchestrator:
    exe = Path(sys.executable).resolve()
    actual_sha = hashlib.sha256(exe.read_bytes()).hexdigest()
    tpl = AllowedCommandTemplate(
        template_id="burgers_1d_mms",
        executable=exe,
        fixed_args=(
            "-m",
            "ueso.solvers.burgers_1d",
            "--config",
            "solver_config.json",
            "--output-dir",
            ".",
        ),
        allowed_env_vars=("PYTHONPATH", "SYSTEMROOT", "PATH"),
    )
    reg = AdapterRegistry()
    reg.register(RestrictedLocalProcessAdapter(allowed_templates=(tpl,)))
    orch = Orchestrator(base_dir, registry=reg)
    orch.authorize_plugin(
        ExecutionAuthorization(
            plugin_id="org.ueso.local-process",
            adapter_ref="local-process",
            executable=exe,
            allowed_args_template=tpl.fixed_args,
            expected_executable_sha256=actual_sha,
        )
    )
    return orch


def test_burgers_1d_ic_bc_stability_conservation_and_determinism() -> None:
    if not _has_numpy():
        pytest.skip("NumPy not installed in this environment")
    import numpy as np

    cfg = BurgersConfig(nx=64, nu=0.05, t_final=0.5)
    r1 = solve_burgers_1d(cfg)
    r2 = solve_burgers_1d(cfg)

    # Initial condition & periodic consistency
    u_ic_ref = exact_solution(r1["x"], 0.0, cfg)
    assert np.allclose(r1["u_initial"], u_ic_ref, atol=1e-15, rtol=0.0)
    assert np.all(np.isfinite(r1["u_numerical"]))

    # Stability metrics & conservation balance residual
    m = r1["metrics"]
    assert m["stability"]["within_linear_bounds"] is True
    assert m["stability"]["cfl_max"] <= cfg.cfl_limit + 1e-12
    assert m["stability"]["diffusion_number_max"] <= cfg.diffusion_limit + 1e-12
    assert m["conservation_balance_residual"] < 1e-12

    # Determinism
    assert np.array_equal(r1["u_numerical"], r2["u_numerical"])
    assert m["errors"] == r2["metrics"]["errors"]


def test_burgers_1d_mesh_and_timestep_refinement_convergence() -> None:
    if not _has_numpy():
        pytest.skip("NumPy not installed in this environment")

    study = run_refinement_study((32, 64, 128, 256))
    levels = study["levels"]
    orders = study["observed_orders"]

    # Errors decrease monotonically with refinement
    for i in range(1, len(levels)):
        assert levels[i]["l2"] < levels[i - 1]["l2"]
        assert levels[i]["l1"] < levels[i - 1]["l1"]
        assert levels[i]["linf"] < levels[i - 1]["linf"]

    # 2nd-order spatial convergence (p ~ 2.0)
    for o in orders:
        assert 1.9 <= o["observed_order_l2"] <= 2.1

    # Temporal refinement on fine grid (nx=256) with RK4
    e_coarse_t = solve_burgers_1d(BurgersConfig(nx=256, dt=0.002))["metrics"]["errors"]["l2"]
    e_fine_t = solve_burgers_1d(BurgersConfig(nx=256, dt=0.001))["metrics"]["errors"]["l2"]
    assert e_fine_t <= e_coarse_t


def test_burgers_1d_default_deny_without_authorization(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path)
    spec = SimulationRunSpec(
        name="unauth-burgers",
        adapter_name="local-process",
        parameters=(ParameterEntry("command_template_id", "burgers_1d_mms"),),
    )
    run = orch.create_run(spec)
    validated = orch.validate_run(run.run_id)
    assert validated.status == RunStatus.UNSUPPORTED
    with pytest.raises(PluginUnauthorizedError):
        orch.plugins.resolve_for_execution("org.ueso.local-process")


def test_five_component_burgers_scientific_workflow_pass_and_fail(tmp_path: Path) -> None:
    if not (
        _has_numpy()
        and WorkflowEngineIntegration.is_live_ewe_available()
        and ComputeDispatcherIntegration.is_live_icd_available()
    ):
        pytest.skip("Requires .venv-ecosystem with numpy, ewe, icd, ueab, and evve")

    orch = _make_authorized_burgers_orchestrator(tmp_path)

    # 1. Passing numerical case (nx=64, rtol=5e-3)
    pass_rep = run_scientific_burgers_workflow(
        orch,
        workflow_id="wf_burgers_pass",
        task_id="solve_64",
        burgers_config={"nx": 64, "nu": 0.05, "t_final": 0.5},
        relative_tolerance=5e-3,
        require_scientific_acceptance=True,
    )
    assert pass_rep.workflow_receipt.status == RunStatus.SUCCEEDED
    assert pass_rep.workflow_receipt.ewe_state == "SUCCEEDED"
    assert pass_rep.evve_outcome.live_evve_used is True
    assert pass_rep.evve_outcome.evve_verdict == "PASS"
    assert pass_rep.scientific_accepted is True
    assert pass_rep.workflow_accepted is True
    assert pass_rep.reservation_state == "RELEASED"
    assert all(r.live_ueab_used and r.ueab_validated for r in pass_rep.artifact_exchange_receipts)

    # Verify reproducibility manifest and metrics artifact contents
    run_pass = orch.get_run(pass_rep.workflow_receipt.run_id)
    ws = Path(run_pass.workspace_path)
    manifest = json.loads((ws / "reproducibility_manifest.json").read_text(encoding="utf-8"))
    metrics = json.loads((ws / "burgers_metrics.json").read_text(encoding="utf-8"))
    assert "burgers_solution.npz" in manifest["artifacts"]
    assert metrics["solver_name"] == "ueso.reference.burgers_1d"
    assert metrics["errors"]["l2"] < 1e-3

    # 2. Intentionally failing numerical case (nx=8, tight rtol=1e-6)
    fail_rep = run_scientific_burgers_workflow(
        orch,
        workflow_id="wf_burgers_fail",
        task_id="solve_8_tight",
        burgers_config={"nx": 8, "nu": 0.05, "t_final": 0.5},
        relative_tolerance=1e-6,
        require_scientific_acceptance=True,
    )
    assert fail_rep.workflow_receipt.status == RunStatus.SUCCEEDED
    assert fail_rep.evve_outcome.evve_verdict == "FAIL"
    assert fail_rep.scientific_accepted is False
    assert fail_rep.workflow_receipt.ewe_state == "FAILED"
    assert fail_rep.workflow_accepted is False
    assert fail_rep.reservation_state == "RELEASED"

    # Journal persisted durably across restart
    orch2 = Orchestrator(tmp_path)
    j_pass = orch2.store.list_integration_journal(run_id=pass_rep.workflow_receipt.run_id)
    assert [e.sequence_number for e in j_pass] == [1, 2, 3, 4, 5]
