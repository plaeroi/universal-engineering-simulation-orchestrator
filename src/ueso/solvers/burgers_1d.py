"""Deterministic 1D viscous Burgers equation reference solver using NumPy.

Governing equation (conservative form with manufactured forcing S(x, t)):
    du/dt + d(u^2 / 2)/dx = nu * d^2 u / dx^2 + S(x, t)

Domain: x in [0, 2*pi), periodic boundary conditions.
Discretization: 2nd-order conservative central flux for advection,
                2nd-order central difference for diffusion,
                classical 4th-order Runge-Kutta (RK4) in time.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import platform
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

SOLVER_NAME = "ueso.reference.burgers_1d"
SOLVER_VERSION = "0.3.6"
METRICS_SCHEMA_VERSION = "2.0.0"
MANIFEST_SCHEMA_VERSION = "2.0.0"
REFERENCE_SOLUTION_ID = "mms_smooth_periodic_v1"


@dataclass(frozen=True, slots=True)
class BurgersConfig:
    """Configuration for the 1D viscous Burgers reference solver."""

    nx: int = 64
    nu: float = 0.05
    t_final: float = 0.5
    dt: float | None = None
    cfl_limit: float = 0.4
    diffusion_limit: float = 0.2
    u0: float = 1.0
    amplitude: float = 0.5
    phase_speed: float = 1.0
    decay_rate: float = 0.1
    use_forcing: bool = True

    def validate(self) -> None:
        if isinstance(self.nx, bool) or not isinstance(self.nx, int) or self.nx < 8:
            raise ValueError("nx must be an integer >= 8")
        if not math.isfinite(self.nu) or self.nu <= 0.0:
            raise ValueError("nu must be finite and > 0")
        if not math.isfinite(self.t_final) or self.t_final <= 0.0:
            raise ValueError("t_final must be finite and > 0")
        if self.dt is not None and (not math.isfinite(self.dt) or self.dt <= 0.0):
            raise ValueError("dt must be finite and > 0 when specified")
        if not math.isfinite(self.cfl_limit) or not (0.0 < self.cfl_limit <= 1.0):
            raise ValueError("cfl_limit must be in (0, 1]")
        if not math.isfinite(self.diffusion_limit) or not (0.0 < self.diffusion_limit <= 0.5):
            raise ValueError("diffusion_limit must be in (0, 0.5]")
        for name, val in (
            ("u0", self.u0),
            ("amplitude", self.amplitude),
            ("phase_speed", self.phase_speed),
            ("decay_rate", self.decay_rate),
        ):
            if not math.isfinite(val):
                raise ValueError(f"{name} must be finite")


def exact_solution(x: Any, t: float, cfg: BurgersConfig) -> Any:
    """Smooth periodic manufactured solution u(x, t) = u0 + A * exp(-alpha*t) * sin(x - c*t)."""
    import numpy as np

    theta = x - cfg.phase_speed * t
    return cfg.u0 + cfg.amplitude * math.exp(-cfg.decay_rate * t) * np.sin(theta)


def manufactured_forcing(x: Any, t: float, cfg: BurgersConfig) -> Any:
    """Exact analytical forcing S(x, t) = du/dt + u*du/dx - nu*d^2u/dx^2."""
    import numpy as np

    if not cfg.use_forcing:
        return np.zeros_like(x)
    theta = x - cfg.phase_speed * t
    env = cfg.amplitude * math.exp(-cfg.decay_rate * t)
    sin_t = np.sin(theta)
    cos_t = np.cos(theta)
    u = cfg.u0 + env * sin_t
    du_dt = env * (-cfg.decay_rate * sin_t - cfg.phase_speed * cos_t)
    du_dx = env * cos_t
    d2u_dx2 = -env * sin_t
    return du_dt + u * du_dx - cfg.nu * d2u_dx2


def compute_error_norms(u_numerical: Any, u_exact: Any, dx: float) -> dict[str, dict[str, float]]:
    """Compute normalized discrete (l1 <= l2 <= linf) and domain-integrated error norms."""
    import numpy as np

    u_num = np.asarray(u_numerical, dtype=np.float64)
    u_ref = np.asarray(u_exact, dtype=np.float64)
    if u_num.ndim != 1 or u_num.size == 0 or u_num.shape != u_ref.shape:
        raise ValueError("u_numerical and u_exact must be non-empty 1D arrays of identical shape")
    if not (bool(np.all(np.isfinite(u_num))) and bool(np.all(np.isfinite(u_ref)))):
        raise ValueError("u_numerical and u_exact must contain only finite values")
    if not math.isfinite(dx) or dx <= 0.0:
        raise ValueError("dx must be finite and > 0")

    err = u_num - u_ref
    abs_err = np.abs(err)
    n_pts = float(err.size)
    l1_norm = float(np.sum(abs_err) / n_pts)
    l2_norm = float(math.sqrt(float(np.sum(err * err) / n_pts)))
    linf = float(np.max(abs_err))
    l1_integral = float(np.sum(abs_err) * dx)
    l2_integral = float(math.sqrt(float(np.sum(err * err) * dx)))
    return {
        "errors": {"l1": l1_norm, "l2": l2_norm, "linf": linf},
        "integral_errors": {
            "l1_integral": l1_integral,
            "l2_integral": l2_integral,
            "linf": linf,
        },
    }


def _rhs(u: Any, x: Any, t: float, dx: float, cfg: BurgersConfig) -> Any:
    """Semi-discrete conservative RHS: -d(u^2/2)/dx + nu*d^2u/dx^2 + S(x, t)."""
    import numpy as np

    u_right = np.roll(u, -1)
    u_left = np.roll(u, 1)
    # Conservative 2nd-order central flux: F_{i+1/2} = 0.5 * (0.5*u_i^2 + 0.5*u_{i+1}^2)
    f_right = 0.25 * (u * u + u_right * u_right)
    f_left = 0.25 * (u_left * u_left + u * u)
    adv = -(f_right - f_left) / dx
    diff = cfg.nu * (u_right - 2.0 * u + u_left) / (dx * dx)
    src = manufactured_forcing(x, t, cfg)
    return adv + diff + src


def solve_burgers_1d(cfg: BurgersConfig) -> dict[str, Any]:
    """Execute the deterministic 1D viscous Burgers solver and return diagnostics + arrays."""
    try:
        import numpy as np
    except ImportError as exc:
        raise RuntimeError(
            "NumPy is required to run ueso.solvers.burgers_1d (install optional [ecosystem])."
        ) from exc

    cfg.validate()
    t_wall_start = time.monotonic()

    domain_length = 2.0 * math.pi
    dx = domain_length / cfg.nx
    x = (np.arange(cfg.nx, dtype=np.float64) + 0.5) * dx

    u_init = exact_solution(x, 0.0, cfg)
    u = u_init.copy()

    u_scale = max(float(np.max(np.abs(u_init))), abs(cfg.u0) + abs(cfg.amplitude), 1e-12)
    dt_adv = cfg.cfl_limit * dx / u_scale
    dt_diff = cfg.diffusion_limit * (dx * dx) / cfg.nu
    dt_stable = min(dt_adv, dt_diff)
    dt = dt_stable if cfg.dt is None else cfg.dt

    n_steps = max(1, math.ceil(cfg.t_final / dt))
    dt = cfg.t_final / n_steps

    cfl_max = 0.0
    diff_num_max = float(cfg.nu * dt / (dx * dx))
    integrated_source = 0.0

    t = 0.0
    for _ in range(n_steps):
        u_max = float(np.max(np.abs(u)))
        cfl_max = max(cfl_max, u_max * dt / dx)

        k1 = _rhs(u, x, t, dx, cfg)
        k2 = _rhs(u + 0.5 * dt * k1, x, t + 0.5 * dt, dx, cfg)
        k3 = _rhs(u + 0.5 * dt * k2, x, t + 0.5 * dt, dx, cfg)
        k4 = _rhs(u + dt * k3, x, t + dt, dx, cfg)
        u = u + (dt / 6.0) * (k1 + 2.0 * k2 + 2.0 * k3 + k4)

        # Track RK4-integrated forcing for discrete conservation/balance check
        s1 = manufactured_forcing(x, t, cfg)
        s2 = manufactured_forcing(x, t + 0.5 * dt, cfg)
        s3 = manufactured_forcing(x, t + dt, cfg)
        integrated_source += float(np.sum((dt / 6.0) * (s1 + 4.0 * s2 + s3)) * dx)

        t += dt
        if not bool(np.all(np.isfinite(u))):
            raise FloatingPointError(f"Non-finite solution detected at t={t:.6g}")

    u_exact = exact_solution(x, cfg.t_final, cfg)
    norms = compute_error_norms(u, u_exact, dx)

    mass_initial = float(np.sum(u_init) * dx)
    mass_final = float(np.sum(u) * dx)
    mass_analytical = float(np.sum(u_exact) * dx)
    mass_change = mass_final - mass_initial
    conservation_residual = abs(mass_change - integrated_source)
    mass_error_vs_analytical = abs(mass_final - mass_analytical)

    elapsed = round(time.monotonic() - t_wall_start, 6)
    return {
        "x": x,
        "u_initial": u_init,
        "u_numerical": u,
        "u_exact": u_exact,
        "metrics": {
            "schema_version": METRICS_SCHEMA_VERSION,
            "solver_name": SOLVER_NAME,
            "solver_version": SOLVER_VERSION,
            "reference_solution_id": REFERENCE_SOLUTION_ID,
            "python_version": platform.python_version(),
            "numpy_version": str(np.__version__),
            "units": "nondimensional (L=2*pi, periodic)",
            "error_normalization": (
                "normalized_discrete (1/N) in 'errors'; domain-integrated [0, 2*pi) in "
                "'integral_errors'"
            ),
            "config": asdict(cfg),
            "discretization": {
                "domain": "[0, 2*pi)",
                "boundary_conditions": "periodic",
                "advection": "2nd-order conservative central flux",
                "diffusion": "2nd-order central difference",
                "time_integration": "RK4",
                "dx": dx,
                "dt_used": dt,
                "n_steps": n_steps,
            },
            "stability": {
                "cfl_max": cfl_max,
                "diffusion_number_max": diff_num_max,
                "dt_stable_bound": dt_stable,
                "within_linear_bounds": dt <= dt_stable * (1.0 + 1e-12),
                "finite_ok": True,
            },
            "errors": norms["errors"],
            "integral_errors": norms["integral_errors"],
            "conservation": {
                "discrete_rk4_balance_residual": conservation_residual,
                "total_mass_initial": mass_initial,
                "total_mass_final": mass_final,
                "analytical_mass_final": mass_analytical,
                "mass_error_vs_analytical": mass_error_vs_analytical,
            },
            "conservation_balance_residual": conservation_residual,
            "elapsed_seconds": elapsed,
        },
    }


def run_refinement_study(
    grid_sizes: tuple[int, ...] = (32, 64, 128, 256),
    *,
    nu: float = 0.05,
    t_final: float = 0.5,
) -> dict[str, Any]:
    """Run a spatial mesh refinement study and compute observed convergence order."""
    rows: list[dict[str, Any]] = []
    for nx in grid_sizes:
        res = solve_burgers_1d(BurgersConfig(nx=nx, nu=nu, t_final=t_final))
        m = res["metrics"]
        rows.append(
            {
                "nx": nx,
                "dx": m["discretization"]["dx"],
                "dt": m["discretization"]["dt_used"],
                "l1": m["errors"]["l1"],
                "l2": m["errors"]["l2"],
                "linf": m["errors"]["linf"],
                "conservation_residual": m["conservation_balance_residual"],
            }
        )

    orders: list[dict[str, float | int]] = []
    for i in range(1, len(rows)):
        e_coarse = float(rows[i - 1]["l2"])
        e_fine = float(rows[i]["l2"])
        h_coarse = float(rows[i - 1]["dx"])
        h_fine = float(rows[i]["dx"])
        p_l2 = math.log(e_coarse / e_fine) / math.log(h_coarse / h_fine)
        orders.append(
            {
                "nx_coarse": int(rows[i - 1]["nx"]),
                "nx_fine": int(rows[i]["nx"]),
                "observed_order_l2": p_l2,
            }
        )

    return {"levels": rows, "observed_orders": orders}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="UESO 1D viscous Burgers reference solver")
    parser.add_argument("--config", type=Path, default=Path("solver_config.json"))
    parser.add_argument("--output-dir", type=Path, default=Path("."))
    args = parser.parse_args(argv)

    cfg_data: dict[str, Any] = {}
    if args.config.exists():
        cfg_data = json.loads(args.config.read_text(encoding="utf-8"))
    cfg = BurgersConfig(**cfg_data)

    out_dir = args.output_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    result = solve_burgers_1d(cfg)

    import numpy as np

    npz_path = out_dir / "burgers_solution.npz"
    np.savez(
        npz_path,
        x=result["x"],
        u_initial=result["u_initial"],
        u_numerical=result["u_numerical"],
        u_exact=result["u_exact"],
    )

    metrics_path = out_dir / "burgers_metrics.json"
    metrics_path.write_text(
        json.dumps(result["metrics"], indent=2, sort_keys=True), encoding="utf-8"
    )

    manifest = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "solver_name": SOLVER_NAME,
        "solver_version": SOLVER_VERSION,
        "reference_solution_id": REFERENCE_SOLUTION_ID,
        "python_version": platform.python_version(),
        "numpy_version": str(np.__version__),
        "units": "nondimensional (L=2*pi, periodic)",
        "artifacts": {
            "burgers_solution.npz": _sha256_file(npz_path),
            "burgers_metrics.json": _sha256_file(metrics_path),
        },
        "config_sha256": hashlib.sha256(
            json.dumps(asdict(cfg), sort_keys=True).encode("utf-8")
        ).hexdigest(),
    }
    manifest_path = out_dir / "reproducibility_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    print(json.dumps({"status": "ok", "l2": result["metrics"]["errors"]["l2"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
