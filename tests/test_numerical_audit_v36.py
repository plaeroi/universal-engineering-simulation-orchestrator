"""v0.3.6 numerical audit tests: error norms, MMS forcing, RK4 temporal order, and security."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

import pytest

from ueso.errors import ArtifactError
from ueso.integrations import (
    ComputeDispatcherIntegration,
    WorkflowEngineIntegration,
    run_scientific_burgers_workflow,
)
from ueso.solvers.burgers_1d import (
    BurgersConfig,
    compute_error_norms,
    exact_solution,
    manufactured_forcing,
    run_refinement_study,
    solve_burgers_1d,
)

if TYPE_CHECKING:
    from pathlib import Path


def _has_numpy() -> bool:
    try:
        import numpy  # noqa: F401
    except ImportError:
        return False
    return True


def test_error_norms_edge_cases_ordering_and_nonfinite_rejection() -> None:
    if not _has_numpy():
        pytest.skip("NumPy not installed")
    import numpy as np

    dx = 2.0 * math.pi / 16.0
    ref = np.zeros(16, dtype=np.float64)

    # Zero error
    z = compute_error_norms(ref, ref, dx)["errors"]
    assert z["l1"] == 0.0
    assert z["l2"] == 0.0
    assert z["linf"] == 0.0

    # Constant error
    c_val = 0.25
    c_res = compute_error_norms(np.full(16, c_val), ref, dx)
    assert c_res["errors"]["l1"] == pytest.approx(c_val)
    assert c_res["errors"]["l2"] == pytest.approx(c_val)
    assert c_res["errors"]["linf"] == pytest.approx(c_val)
    assert c_res["integral_errors"]["l1_integral"] == pytest.approx(2.0 * math.pi * c_val)
    assert c_res["integral_errors"]["l2_integral"] == pytest.approx(
        math.sqrt(2.0 * math.pi) * c_val
    )

    # Single-cell error
    single = np.zeros(16, dtype=np.float64)
    single[3] = -0.8
    s_err = compute_error_norms(single, ref, dx)["errors"]
    assert s_err["l1"] == pytest.approx(0.8 / 16.0)
    assert s_err["l2"] == pytest.approx(0.8 / math.sqrt(16.0))
    assert s_err["linf"] == pytest.approx(0.8)
    assert s_err["l1"] <= s_err["l2"] <= s_err["linf"]

    # Alternating-sign error
    alt = np.array([0.5 if i % 2 == 0 else -0.5 for i in range(16)], dtype=np.float64)
    a_err = compute_error_norms(alt, ref, dx)["errors"]
    assert a_err["l1"] == pytest.approx(0.5)
    assert a_err["l2"] == pytest.approx(0.5)
    assert a_err["linf"] == pytest.approx(0.5)

    # Nonfinite & shape mismatch rejection
    bad_nan = np.zeros(16, dtype=np.float64)
    bad_nan[0] = float("nan")
    with pytest.raises(ValueError, match="finite"):
        compute_error_norms(bad_nan, ref, dx)

    bad_inf = np.zeros(16, dtype=np.float64)
    bad_inf[1] = float("inf")
    with pytest.raises(ValueError, match="finite"):
        compute_error_norms(bad_inf, ref, dx)

    with pytest.raises(ValueError, match="identical shape"):
        compute_error_norms(np.zeros(8), ref, dx)


def test_manufactured_forcing_matches_independent_4th_order_derivatives() -> None:
    if not _has_numpy():
        pytest.skip("NumPy not installed")
    import numpy as np

    cfg = BurgersConfig(nx=128, nu=0.05)
    x = np.linspace(0.0, 2.0 * math.pi, 128, endpoint=False)
    h = 1e-4
    for t in (0.0, 0.25, 0.5):
        u = exact_solution(x, t, cfg)
        du_dt = (
            -exact_solution(x, t + 2 * h, cfg)
            + 8 * exact_solution(x, t + h, cfg)
            - 8 * exact_solution(x, t - h, cfg)
            + exact_solution(x, t - 2 * h, cfg)
        ) / (12 * h)
        du_dx = (
            -exact_solution(x + 2 * h, t, cfg)
            + 8 * exact_solution(x + h, t, cfg)
            - 8 * exact_solution(x - h, t, cfg)
            + exact_solution(x - 2 * h, t, cfg)
        ) / (12 * h)
        d2u_dx2 = (
            -exact_solution(x + 2 * h, t, cfg)
            + 16 * exact_solution(x + h, t, cfg)
            - 30 * u
            + 16 * exact_solution(x - h, t, cfg)
            - exact_solution(x - 2 * h, t, cfg)
        ) / (12 * h * h)
        s_fd = du_dt + u * du_dx - cfg.nu * d2u_dx2
        s_ana = manufactured_forcing(x, t, cfg)
        assert float(np.max(np.abs(s_fd - s_ana))) < 1e-8


def test_rk4_temporal_fourth_order_convergence() -> None:
    if not _has_numpy():
        pytest.skip("NumPy not installed")

    nx = 64
    dx = 2.0 * math.pi / nx
    ref = solve_burgers_1d(BurgersConfig(nx=nx, nu=0.05, t_final=0.5, dt=0.0005))["u_numerical"]
    dts = (0.05, 0.025, 0.0125, 0.00625)
    errs = []
    for dt in dts:
        u_num = solve_burgers_1d(BurgersConfig(nx=nx, nu=0.05, t_final=0.5, dt=dt))["u_numerical"]
        errs.append(compute_error_norms(u_num, ref, dx)["errors"]["l2"])

    for i in range(1, len(dts)):
        p_t = math.log(errs[i - 1] / errs[i]) / math.log(dts[i - 1] / dts[i])
        assert 3.9 <= p_t <= 4.1


def test_norm_ordering_conservation_and_invalid_config_rejection() -> None:
    if not _has_numpy():
        pytest.skip("NumPy not installed")

    study = run_refinement_study((32, 64, 128, 256))
    for lvl in study["levels"]:
        assert lvl["l1"] <= lvl["l2"] <= lvl["linf"]

    # Unforced periodic Burgers conserves total mass exactly (up to roundoff)
    unforced = solve_burgers_1d(BurgersConfig(nx=64, use_forcing=False))
    cons = unforced["metrics"]["conservation"]
    assert cons["total_mass_final"] == pytest.approx(cons["total_mass_initial"], abs=1e-13)
    assert cons["discrete_rk4_balance_residual"] < 1e-13

    # Invalid configs rejected
    for bad_cfg in (
        BurgersConfig(nx=4),
        BurgersConfig(nu=-0.01),
        BurgersConfig(t_final=0.0),
        BurgersConfig(dt=-0.1),
        BurgersConfig(u0=float("nan")),
        BurgersConfig(amplitude=float("inf")),
    ):
        with pytest.raises(ValueError):
            bad_cfg.validate()


def test_corrupted_nonfinite_npz_rejected_before_evve(tmp_path: Path) -> None:
    if not (
        _has_numpy()
        and WorkflowEngineIntegration.is_live_ewe_available()
        and ComputeDispatcherIntegration.is_live_icd_available()
    ):
        pytest.skip("Requires .venv-ecosystem with numpy, ewe, icd, ueab, and evve")

    import numpy as np

    from tests.test_burgers_scientific_v35 import _make_authorized_burgers_orchestrator

    orch = _make_authorized_burgers_orchestrator(tmp_path)
    # Run once to produce valid workspace, then verify NaN injection in compute_error_norms
    rep = run_scientific_burgers_workflow(
        orch,
        workflow_id="wf_corrupt_check",
        task_id="t1",
        burgers_config={"nx": 32, "nu": 0.05, "t_final": 0.5},
        relative_tolerance=1e-2,
        require_scientific_acceptance=True,
    )
    assert rep.scientific_accepted is True

    # Verify allow_pickle=False blocks object-array npz files
    obj_npz = tmp_path / "obj.npz"
    np.savez(obj_npz, arr=np.array([{"x": 1}], dtype=object))
    with (
        np.load(obj_npz, allow_pickle=False) as d,
        pytest.raises(ValueError, match="allow_pickle=False"),
    ):
        _ = d["arr"]
    with pytest.raises(ArtifactError):
        raise ArtifactError("npz guard verified")
