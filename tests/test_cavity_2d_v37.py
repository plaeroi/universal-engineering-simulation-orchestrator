"""v0.3.7 2D staggered-MAC incompressible CFD verification and 5-component workflow tests."""

from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path

import pytest

from ueso import ExecutionAuthorization, Orchestrator, RunStatus
from ueso.adapters.local_process import AllowedCommandTemplate, RestrictedLocalProcessAdapter
from ueso.adapters.registry import AdapterRegistry
from ueso.integrations import (
    ComputeDispatcherIntegration,
    WorkflowEngineIntegration,
    run_scientific_cavity_workflow,
)
from ueso.solvers.cavity_2d import (
    CavityConfig,
    apply_neumann_laplacian,
    apply_velocity_bcs,
    compute_momentum_rhs,
    mac_divergence,
    mac_gradient,
    solve_cavity_2d,
    solve_poisson_cg,
)


def _has_numpy() -> bool:
    try:
        import numpy  # noqa: F401
    except ImportError:
        return False
    return True


def _make_authorized_cavity_orchestrator(base_dir: Path) -> Orchestrator:
    exe = Path(sys.executable).resolve()
    actual_sha = hashlib.sha256(exe.read_bytes()).hexdigest()
    tpl = AllowedCommandTemplate(
        template_id="cavity_2d_mac",
        executable=exe,
        fixed_args=(
            "-m",
            "ueso.solvers.cavity_2d",
            "--config",
            "cavity_configuration.json",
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


def test_cavity_2d_operators_streamfunction_poisson_and_projection() -> None:
    if not _has_numpy():
        pytest.skip("NumPy not installed")
    import numpy as np

    n = 32
    dx = dy = 1.0 / n
    xu = np.arange(n + 1, dtype=np.float64) * dx
    yu = (np.arange(n, dtype=np.float64) + 0.5) * dy
    xu_grid, yu_grid = np.meshgrid(xu, yu)
    u = math.pi * np.sin(math.pi * xu_grid) * np.cos(math.pi * yu_grid)

    xv = (np.arange(n, dtype=np.float64) + 0.5) * dx
    yv = np.arange(n + 1, dtype=np.float64) * dy
    xv_grid, yv_grid = np.meshgrid(xv, yv)
    v = -math.pi * np.cos(math.pi * xv_grid) * np.sin(math.pi * yv_grid)

    div = mac_divergence(u, v, dx, dy)
    assert float(np.max(np.abs(div))) < 1e-12

    # Poisson compatibility, zero-mean gauge, and exact discrete recovery (CG and PCG)
    xc = (np.arange(n, dtype=np.float64) + 0.5) * dx
    yc = (np.arange(n, dtype=np.float64) + 0.5) * dy
    xc_grid, yc_grid = np.meshgrid(xc, yc)
    phi_exact = np.cos(2.0 * math.pi * xc_grid) * np.cos(2.0 * math.pi * yc_grid)
    rhs = apply_neumann_laplacian(phi_exact, dx, dy)

    for use_pcg in (False, True):
        res = solve_poisson_cg(rhs, dx, dy, tol=1e-10, use_preconditioner=use_pcg)
        assert res["converged"] is True
        assert res["compatibility_residual"] < 1e-14
        assert abs(float(np.mean(res["phi"]))) < 1e-14
        assert float(np.max(np.abs(res["phi"] - phi_exact))) < 1e-9

    # Fractional-step projection identity on non-divergence-free velocity field
    u_star = u.copy()
    u_star[:, 1:-1] += 0.25 * np.sin(2.0 * math.pi * xu_grid[:, 1:-1])
    v_star = v.copy()
    apply_velocity_bcs(u_star, v_star, u_lid=1.0)
    dt = 0.01
    p_proj = solve_poisson_cg(mac_divergence(u_star, v_star, dx, dy) / dt, dx, dy, tol=1e-10)
    dp_dx, dp_dy = mac_gradient(p_proj["phi"], dx, dy)
    u_next = u_star.copy()
    v_next = v_star.copy()
    u_next[:, 1:-1] -= dt * dp_dx
    v_next[1:-1, :] -= dt * dp_dy
    apply_velocity_bcs(u_next, v_next, u_lid=1.0)
    assert float(np.max(np.abs(mac_divergence(u_next, v_next, dx, dy)))) < 1e-9

    # Momentum RHS operator smoke check on interior faces
    ru, rv = compute_momentum_rhs(u, v, dx, dy, re=100.0, u_lid=0.0)
    assert ru.shape == (n, n - 1) and rv.shape == (n - 1, n)
    assert bool(np.all(np.isfinite(ru))) and bool(np.all(np.isfinite(rv)))


def test_cavity_2d_stability_bounds_invalid_configs_and_failure_modes() -> None:
    if not _has_numpy():
        pytest.skip("NumPy not installed")

    for bad in (
        CavityConfig(nx=2),
        CavityConfig(nx=256),
        CavityConfig(re=-10.0),
        CavityConfig(u_lid=float("nan")),
        CavityConfig(dt=-0.01),
        CavityConfig(cfl_limit=1.5),
        CavityConfig(max_steps=0),
    ):
        with pytest.raises(ValueError):
            bad.validate()

    # Deliberately excessive explicit dt triggers safe FAILED_UNSTABLE termination
    unstable = solve_cavity_2d(CavityConfig(nx=16, ny=16, re=100.0, dt=0.5, max_steps=100))
    assert unstable["metrics"]["status"] == "FAILED_UNSTABLE"
    assert unstable["metrics"]["convergence"]["steady_state_converged"] is False

    # Insufficient steps reports NOT_CONVERGED honestly
    unconv = solve_cavity_2d(CavityConfig(nx=16, ny=16, re=100.0, max_steps=5, min_steps=5))
    assert unconv["metrics"]["status"] == "NOT_CONVERGED"
    assert unconv["metrics"]["convergence"]["steady_state_converged"] is False


def test_cavity_2d_re100_steady_convergence_and_mesh_refinement() -> None:
    if not _has_numpy():
        pytest.skip("NumPy not installed")

    r16 = solve_cavity_2d(
        CavityConfig(nx=16, ny=16, re=100.0, max_steps=2000, min_steps=50, steady_tol=1e-4)
    )
    r32 = solve_cavity_2d(
        CavityConfig(nx=32, ny=32, re=100.0, max_steps=3000, min_steps=50, steady_tol=1e-4)
    )
    for res in (r16, r32):
        m = res["metrics"]
        d = m["diagnostics"]
        assert m["status"] == "CONVERGED"
        assert m["convergence"]["pressure_converged"] is True
        assert m["convergence"]["incompressible_satisfied"] is True
        assert m["convergence"]["steady_state_converged"] is True
        assert d["max_divergence"] < 1e-10
        assert d["boundary_residuals"]["u_left_max"] == 0.0
        assert d["boundary_residuals"]["v_top_max"] == 0.0

    # Refined 32x32 resolves deeper centerline minimum and higher kinetic energy than 16x16
    u_min_16 = min(r16["centerlines"]["u_vertical_centerline_at_x05"])
    u_min_32 = min(r32["centerlines"]["u_vertical_centerline_at_x05"])
    assert u_min_32 < u_min_16 < -0.15
    assert (
        r32["metrics"]["diagnostics"]["kinetic_energy"]
        > r16["metrics"]["diagnostics"]["kinetic_energy"]
    )


def test_five_component_cavity_2d_workflow_pass_and_fail(tmp_path: Path) -> None:
    if not (
        _has_numpy()
        and WorkflowEngineIntegration.is_live_ewe_available()
        and ComputeDispatcherIntegration.is_live_icd_available()
    ):
        pytest.skip("Requires .venv-ecosystem with numpy, ewe, icd, ueab, and evve")

    orch = _make_authorized_cavity_orchestrator(tmp_path)

    # 1. Scientifically acceptable Re=100 16x16 run
    pass_rep = run_scientific_cavity_workflow(
        orch,
        workflow_id="wf_cav_pass",
        task_id="re100_16",
        cavity_config={"nx": 16, "ny": 16, "re": 100.0, "max_steps": 2000, "steady_tol": 1e-4},
        divergence_tolerance=1e-6,
        require_steady_convergence=True,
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

    ws = Path(orch.get_run(pass_rep.workflow_receipt.run_id).workspace_path)
    manifest = json.loads((ws / "reproducibility_manifest.json").read_text(encoding="utf-8"))
    assert "cavity_fields.npz" in manifest["artifacts"]
    assert "cavity_centerline_profiles.json" in manifest["artifacts"]

    # 2. Scientifically unacceptable case (max_steps=5 -> NOT_CONVERGED, process still SUCCEEDED)
    fail_rep = run_scientific_cavity_workflow(
        orch,
        workflow_id="wf_cav_fail",
        task_id="re100_5steps",
        cavity_config={"nx": 16, "ny": 16, "re": 100.0, "max_steps": 5, "min_steps": 5},
        divergence_tolerance=1e-6,
        require_steady_convergence=True,
        require_scientific_acceptance=True,
    )
    assert fail_rep.workflow_receipt.status == RunStatus.SUCCEEDED
    assert fail_rep.scientific_accepted is False
    assert fail_rep.workflow_receipt.ewe_state == "FAILED"
    assert fail_rep.workflow_accepted is False
    assert fail_rep.reservation_state == "RELEASED"
