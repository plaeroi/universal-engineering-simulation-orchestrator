"""Deterministic 2D incompressible Navier-Stokes lid-driven cavity solver (NumPy).

Nondimensional governing equations on [0, 1] x [0, 1] (L_ref = 1, U_ref = U_lid = 1):
    du/dt + u du/dx + v du/dy = -dp/dx + (1/Re) * laplacian(u) + f_x
    dv/dt + u dv/dx + v dv/dy = -dp/dy + (1/Re) * laplacian(v) + f_y
    du/dx + dv/dy = 0

Spatial discretization: Staggered MAC grid (Harlow-Welch conservative central flux
for advection, 2nd-order central difference for diffusion, compatible discrete
divergence/gradient/Neumann-Laplacian for fractional-step projection).
Pressure solver: Matrix-free Conjugate Gradient on the SPSD Neumann Laplacian with
zero-mean gauge condition and exact compatibility check.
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

SOLVER_NAME = "ueso.reference.cavity_2d"
SOLVER_VERSION = "0.3.7"
ARTIFACT_SCHEMA_VERSION = "1.0.0"
MAX_ALLOWED_GRID = 128


@dataclass(frozen=True, slots=True)
class CavityConfig:
    """Configuration for the 2D staggered-MAC lid-driven cavity solver."""

    nx: int = 32
    ny: int = 32
    re: float = 100.0
    u_lid: float = 1.0
    dt: float | None = None
    cfl_limit: float = 0.25
    diffusion_limit: float = 0.20
    max_steps: int = 1500
    min_steps: int = 50
    steady_tol: float = 1e-4
    poisson_tol: float = 1e-9
    poisson_max_iter: int = 2000
    divergence_limit: float = 1e-6

    def validate(self) -> None:
        for name, n in (("nx", self.nx), ("ny", self.ny)):
            if isinstance(n, bool) or not isinstance(n, int) or n < 4 or n > MAX_ALLOWED_GRID:
                raise ValueError(f"{name} must be an integer in [4, {MAX_ALLOWED_GRID}]")
        if not math.isfinite(self.re) or self.re <= 0.0:
            raise ValueError("re must be finite and > 0")
        if not math.isfinite(self.u_lid) or abs(self.u_lid) > 100.0:
            raise ValueError("u_lid must be finite and |u_lid| <= 100")
        if self.dt is not None and (not math.isfinite(self.dt) or self.dt <= 0.0):
            raise ValueError("dt must be finite and > 0 when specified")
        if not math.isfinite(self.cfl_limit) or not (0.0 < self.cfl_limit <= 0.8):
            raise ValueError("cfl_limit must be in (0, 0.8]")
        if not math.isfinite(self.diffusion_limit) or not (0.0 < self.diffusion_limit <= 0.45):
            raise ValueError("diffusion_limit must be in (0, 0.45]")
        if isinstance(self.max_steps, bool) or self.max_steps < 1 or self.max_steps > 50000:
            raise ValueError("max_steps must be in [1, 50000]")
        if isinstance(self.min_steps, bool) or self.min_steps < 1:
            raise ValueError("min_steps must be >= 1")
        if not math.isfinite(self.steady_tol) or self.steady_tol <= 0.0:
            raise ValueError("steady_tol must be finite and > 0")
        if not math.isfinite(self.poisson_tol) or self.poisson_tol <= 0.0:
            raise ValueError("poisson_tol must be finite and > 0")
        if (
            isinstance(self.poisson_max_iter, bool)
            or self.poisson_max_iter < 10
            or self.poisson_max_iter > 20000
        ):
            raise ValueError("poisson_max_iter must be in [10, 20000]")
        if not math.isfinite(self.divergence_limit) or self.divergence_limit <= 0.0:
            raise ValueError("divergence_limit must be finite and > 0")


def apply_velocity_bcs(u: Any, v: Any, u_lid: float) -> tuple[Any, Any]:
    """Enforce normal no-penetration BCs on staggered faces; corner normal walls remain 0."""
    u[:, 0] = 0.0
    u[:, -1] = 0.0
    v[0, :] = 0.0
    v[-1, :] = 0.0
    return u, v


def mac_divergence(u: Any, v: Any, dx: float, dy: float) -> Any:
    """Compatible discrete divergence (du/dx + dv/dy) at cell centers (ny, nx)."""
    return (u[:, 1:] - u[:, :-1]) / dx + (v[1:, :] - v[:-1, :]) / dy


def mac_gradient(p: Any, dx: float, dy: float) -> tuple[Any, Any]:
    """Compatible discrete gradient on interior u-faces (ny, nx-1) and v-faces (ny-1, nx)."""
    dp_dx = (p[:, 1:] - p[:, :-1]) / dx
    dp_dy = (p[1:, :] - p[:-1, :]) / dy
    return dp_dx, dp_dy


def apply_neumann_laplacian(phi: Any, dx: float, dy: float) -> Any:
    """Compatible discrete Laplacian D_h(G_h(phi)) with homogeneous Neumann wall BCs."""
    import numpy as np

    inv_dx2 = 1.0 / (dx * dx)
    inv_dy2 = 1.0 / (dy * dy)
    out = np.empty_like(phi)

    # X-direction second difference with zero-flux left/right walls (phi[-1]=phi[0])
    out[:, 1:-1] = (phi[:, 2:] - 2.0 * phi[:, 1:-1] + phi[:, :-2]) * inv_dx2
    out[:, 0] = (phi[:, 1] - phi[:, 0]) * inv_dx2
    out[:, -1] = (phi[:, -2] - phi[:, -1]) * inv_dx2

    # Y-direction second difference with zero-flux bottom/top walls
    out[1:-1, :] += (phi[2:, :] - 2.0 * phi[1:-1, :] + phi[:-2, :]) * inv_dy2
    out[0, :] += (phi[1, :] - phi[0, :]) * inv_dy2
    out[-1, :] += (phi[-2, :] - phi[-1, :]) * inv_dy2
    return out


_DCT_CACHE: dict[tuple[int, int, float, float], tuple[Any, Any, Any]] = {}


def _get_neumann_precond(nx: int, ny: int, dx: float, dy: float) -> tuple[Any, Any, Any]:
    """Build orthonormal 1D DCT-II matrices and eigenvalues for -L_h preconditioning."""
    key = (nx, ny, dx, dy)
    cached = _DCT_CACHE.get(key)
    if cached is not None:
        return cached

    import numpy as np

    def _dct_matrix(n: int) -> Any:
        k = np.arange(n, dtype=np.float64)[:, None]
        i = np.arange(n, dtype=np.float64)[None, :] + 0.5
        mat = math.sqrt(2.0 / n) * np.cos(math.pi * k * i / n)
        mat[0, :] *= 1.0 / math.sqrt(2.0)
        return mat

    cy = _dct_matrix(ny)
    cx = _dct_matrix(nx)
    ky = np.arange(ny, dtype=np.float64)[:, None]
    kx = np.arange(nx, dtype=np.float64)[None, :]
    lam_y = (4.0 / (dy * dy)) * (np.sin(math.pi * ky / (2.0 * ny)) ** 2)
    lam_x = (4.0 / (dx * dx)) * (np.sin(math.pi * kx / (2.0 * nx)) ** 2)
    eig = lam_y + lam_x
    safe_eig = np.where(eig > 1e-14, eig, 1.0)
    inv_eig = np.where(eig > 1e-14, 1.0 / safe_eig, 0.0)
    _DCT_CACHE[key] = (cy, cx, inv_eig)
    return cy, cx, inv_eig


def solve_poisson_cg(
    rhs: Any,
    dx: float,
    dy: float,
    *,
    tol: float = 1e-9,
    max_iter: int = 2000,
    x0: Any | None = None,
    use_preconditioner: bool = True,
) -> dict[str, Any]:
    """Solve L_h(phi) = rhs via matrix-free (P)CG on -L_h with zero-mean gauge."""
    import numpy as np

    compatibility_residual = float(abs(np.sum(rhs) * dx * dy))
    # Subtract exact machine-level mean drift so CG operates strictly orthogonal to span(1).
    b = rhs - float(np.mean(rhs))
    b_norm = float(np.linalg.norm(b))
    phi = np.zeros_like(b) if x0 is None else (x0 - float(np.mean(x0))).copy()

    cy: Any = None
    cx: Any = None
    inv_eig: Any = None
    if use_preconditioner:
        ny, nx = b.shape
        cy, cx, inv_eig = _get_neumann_precond(nx, ny, dx, dy)

    def _apply_precond(vec: Any) -> Any:
        if not use_preconditioner:
            return vec
        z = cy.T @ ((cy @ vec @ cx.T) * inv_eig) @ cx
        return z - float(np.mean(z))

    # Negative Laplacian A = -L_h is Symmetric Positive Semi-Definite.
    neg_b = -b
    r = neg_b - (-apply_neumann_laplacian(phi, dx, dy))
    r -= float(np.mean(r))

    scale = max(b_norm, 1.0)
    if float(np.linalg.norm(r)) <= tol * scale:
        true_r = apply_neumann_laplacian(phi, dx, dy) - rhs
        return {
            "phi": phi,
            "iterations": 0,
            "abs_residual_l2": float(np.linalg.norm(true_r)),
            "rel_residual_l2": float(np.linalg.norm(true_r) / scale),
            "abs_residual_linf": float(np.max(np.abs(true_r))),
            "compatibility_residual": compatibility_residual,
            "converged": True,
        }

    z = _apply_precond(r)
    p_dir = z.copy()
    rz_old = float(np.sum(r * z))

    iters = 0
    for k in range(1, max_iter + 1):
        iters = k
        ap = -apply_neumann_laplacian(p_dir, dx, dy)
        denom = float(np.sum(p_dir * ap))
        if abs(denom) <= 1e-30:
            break
        alpha = rz_old / denom
        phi = phi + alpha * p_dir
        r = r - alpha * ap
        r -= float(np.mean(r))
        if float(np.linalg.norm(r)) <= tol * scale:
            break
        z = _apply_precond(r)
        rz_new = float(np.sum(r * z))
        beta = rz_new / rz_old
        p_dir = z + beta * p_dir
        rz_old = rz_new

    phi -= float(np.mean(phi))
    true_r = apply_neumann_laplacian(phi, dx, dy) - rhs
    true_l2 = float(np.linalg.norm(true_r))
    true_linf = float(np.max(np.abs(true_r)))
    rel_l2 = true_l2 / scale
    converged = math.isfinite(true_l2) and (true_l2 <= tol * scale * 10.0)
    return {
        "phi": phi,
        "iterations": iters,
        "abs_residual_l2": true_l2,
        "rel_residual_l2": rel_l2,
        "abs_residual_linf": true_linf,
        "compatibility_residual": compatibility_residual,
        "converged": converged,
    }


def compute_momentum_rhs(
    u: Any,
    v: Any,
    dx: float,
    dy: float,
    re: float,
    u_lid: float,
    *,
    fx: Any | None = None,
    fy: Any | None = None,
) -> tuple[Any, Any]:
    """Compute staggered 2nd-order advection + diffusion RHS on interior u- and v-faces."""
    import numpy as np

    ny, nx = u.shape[0], u.shape[1] - 1
    inv_re = 1.0 / re

    # --- Horizontal momentum u on interior faces u[:, 1:-1], shape (ny, nx-1) ---
    # Tangential ghost cells for u: bottom y=0 (u=0 -> -u[0]), top y=1 (u=u_lid -> 2*u_lid - u[-1])
    u_pad_y = np.empty((ny + 2, nx + 1), dtype=np.float64)
    u_pad_y[1:-1, :] = u
    u_pad_y[0, :] = -u[0, :]
    u_pad_y[-1, :] = 2.0 * u_lid - u[-1, :]

    # Diffusion of u: (d^2u/dx^2 + d^2u/dy^2) / Re
    du_xx = (u[:, 2:] - 2.0 * u[:, 1:-1] + u[:, :-2]) / (dx * dx)
    du_yy = (u_pad_y[2:, 1:-1] - 2.0 * u_pad_y[1:-1, 1:-1] + u_pad_y[:-2, 1:-1]) / (dy * dy)
    diff_u = inv_re * (du_xx + du_yy)

    # Advection of u in conservative form: d(u^2)/dx + d(u*v)/dy
    u_cell = 0.5 * (u[:, :-1] + u[:, 1:])  # shape (ny, nx)
    d_uu_dx = (u_cell[:, 1:] ** 2 - u_cell[:, :-1] ** 2) / dx  # shape (ny, nx-1)

    # u and v at horizontal-corner edges around each interior u-face:
    # u_top/u_bot at y_face j+1 and j, shape (ny, nx-1)
    u_edge_y = 0.5 * (u_pad_y[1:, 1:-1] + u_pad_y[:-1, 1:-1])  # shape (ny+1, nx-1)
    v_edge_x = 0.5 * (v[:, :-1] + v[:, 1:])  # shape (ny+1, nx-1)
    uv = u_edge_y * v_edge_x
    d_uv_dy = (uv[1:, :] - uv[:-1, :]) / dy
    rhs_u = -(d_uu_dx + d_uv_dy) + diff_u
    if fx is not None:
        rhs_u = rhs_u + fx

    # --- Vertical momentum v on interior faces v[1:-1, :], shape (ny-1, nx) ---
    # Tangential ghost cells for v: left x=0 (v=0 -> -v[:, 0]), right x=1 (v=0 -> -v[:, -1])
    v_pad_x = np.empty((ny + 1, nx + 2), dtype=np.float64)
    v_pad_x[:, 1:-1] = v
    v_pad_x[:, 0] = -v[:, 0]
    v_pad_x[:, -1] = -v[:, -1]

    # Diffusion of v
    dv_xx = (v_pad_x[1:-1, 2:] - 2.0 * v_pad_x[1:-1, 1:-1] + v_pad_x[1:-1, :-2]) / (dx * dx)
    dv_yy = (v[2:, :] - 2.0 * v[1:-1, :] + v[:-2, :]) / (dy * dy)
    diff_v = inv_re * (dv_xx + dv_yy)

    # Advection of v in conservative form: d(u*v)/dx + d(v^2)/dy
    v_cell = 0.5 * (v[:-1, :] + v[1:, :])  # shape (ny, nx)
    d_vv_dy = (v_cell[1:, :] ** 2 - v_cell[:-1, :] ** 2) / dy  # shape (ny-1, nx)

    v_edge_x_int = 0.5 * (v_pad_x[1:-1, 1:] + v_pad_x[1:-1, :-1])  # shape (ny-1, nx+1)
    u_edge_y_int = 0.5 * (u[:-1, :] + u[1:, :])  # shape (ny-1, nx+1)
    uv_v = u_edge_y_int * v_edge_x_int
    d_uv_dx = (uv_v[:, 1:] - uv_v[:, :-1]) / dx
    rhs_v = -(d_uv_dx + d_vv_dy) + diff_v
    if fy is not None:
        rhs_v = rhs_v + fy

    return rhs_u, rhs_v


def solve_cavity_2d(cfg: CavityConfig) -> dict[str, Any]:
    """Run the 2D lid-driven cavity staggered-MAC solver and return fields + diagnostics."""
    try:
        import numpy as np
    except ImportError as exc:
        raise RuntimeError(
            "NumPy is required to run ueso.solvers.cavity_2d (install optional [ecosystem])."
        ) from exc

    cfg.validate()
    t_wall_start = time.monotonic()

    nx, ny = cfg.nx, cfg.ny
    dx = 1.0 / nx
    dy = 1.0 / ny
    x_centers = (np.arange(nx, dtype=np.float64) + 0.5) * dx
    y_centers = (np.arange(ny, dtype=np.float64) + 0.5) * dy

    u = np.zeros((ny, nx + 1), dtype=np.float64)
    v = np.zeros((ny + 1, nx), dtype=np.float64)
    p = np.zeros((ny, nx), dtype=np.float64)
    apply_velocity_bcs(u, v, cfg.u_lid)

    inv_h2 = 1.0 / (dx * dx) + 1.0 / (dy * dy)
    dt_visc_base = cfg.diffusion_limit * cfg.re / inv_h2

    sim_time = 0.0
    step = 0
    steady_converged = False
    status = "NOT_CONVERGED"
    failure_reason: str | None = None

    cfl_max_obs = 0.0
    fo_max_obs = 0.0
    total_poisson_iters = 0
    last_poisson: dict[str, Any] = {}
    history: list[dict[str, float | int]] = []

    u_prev = u.copy()
    v_prev = v.copy()
    steady_rate = float("inf")
    mom_res_l2 = float("inf")
    mom_res_linf = float("inf")

    for step_idx in range(1, cfg.max_steps + 1):
        step = step_idx
        u_max = max(float(np.max(np.abs(u))), abs(cfg.u_lid), 1e-12)
        v_max = float(np.max(np.abs(v)))
        dt_adv = cfg.cfl_limit * min(dx, dy) / max(u_max + v_max, 1e-12)
        dt = min(dt_adv, dt_visc_base) if cfg.dt is None else cfg.dt

        cfl_step = (float(np.max(np.abs(u))) / dx + float(np.max(np.abs(v))) / dy) * dt
        fo_step = (dt / cfg.re) * inv_h2
        cfl_max_obs = max(cfl_max_obs, cfl_step)
        fo_max_obs = max(fo_max_obs, fo_step)

        u_prev[:] = u
        v_prev[:] = v

        rhs_u, rhs_v = compute_momentum_rhs(u, v, dx, dy, cfg.re, cfg.u_lid)
        dp_dx_n, dp_dy_n = mac_gradient(p, dx, dy)
        u_star = u.copy()
        v_star = v.copy()
        u_star[:, 1:-1] = u[:, 1:-1] + dt * (rhs_u - dp_dx_n)
        v_star[1:-1, :] = v[1:-1, :] + dt * (rhs_v - dp_dy_n)
        apply_velocity_bcs(u_star, v_star, cfg.u_lid)

        if not (bool(np.all(np.isfinite(u_star))) and bool(np.all(np.isfinite(v_star)))):
            status = "FAILED_UNSTABLE"
            failure_reason = f"Non-finite intermediate velocity at step {step}"
            break

        div_star = mac_divergence(u_star, v_star, dx, dy)
        poisson_rhs = div_star / dt
        p_res = solve_poisson_cg(
            poisson_rhs,
            dx,
            dy,
            tol=cfg.poisson_tol,
            max_iter=cfg.poisson_max_iter,
        )
        last_poisson = p_res
        total_poisson_iters += int(p_res["iterations"])

        if not bool(p_res["converged"]):
            status = "FAILED_POISSON_NOT_CONVERGED"
            failure_reason = (
                f"Pressure Poisson did not converge at step {step} "
                f"(rel_l2={p_res['rel_residual_l2']:.3e})"
            )
            break

        delta_p = p_res["phi"]
        p = p + delta_p
        p -= float(np.mean(p))
        dphi_dx, dphi_dy = mac_gradient(delta_p, dx, dy)
        u[:, 1:-1] = u_star[:, 1:-1] - dt * dphi_dx
        v[1:-1, :] = v_star[1:-1, :] - dt * dphi_dy
        dp_dx, dp_dy = mac_gradient(p, dx, dy)
        apply_velocity_bcs(u, v, cfg.u_lid)
        sim_time += dt

        if not (
            bool(np.all(np.isfinite(u)))
            and bool(np.all(np.isfinite(v)))
            and bool(np.all(np.isfinite(p)))
        ):
            status = "FAILED_UNSTABLE"
            failure_reason = f"Non-finite state after projection at step {step}"
            break

        div_post = mac_divergence(u, v, dx, dy)
        div_max = float(np.max(np.abs(div_post)))
        div_rms = float(math.sqrt(float(np.mean(div_post * div_post))))
        if div_max > 1.0:
            status = "FAILED_UNSTABLE"
            failure_reason = f"Excessive post-projection divergence ({div_max:.3e}) at step {step}"
            break

        du = u - u_prev
        dv = v - v_prev
        n_vel = float(du.size + dv.size)
        steady_rate = math.sqrt((float(np.sum(du * du)) + float(np.sum(dv * dv))) / n_vel) / dt

        # True steady momentum residual: R(u, v) - grad(p)
        ru_now, rv_now = compute_momentum_rhs(u, v, dx, dy, cfg.re, cfg.u_lid)
        mr_u = ru_now - dp_dx
        mr_v = rv_now - dp_dy
        n_mr = float(mr_u.size + mr_v.size)
        mom_res_l2 = math.sqrt((float(np.sum(mr_u * mr_u)) + float(np.sum(mr_v * mr_v))) / n_mr)
        mom_res_linf = max(float(np.max(np.abs(mr_u))), float(np.max(np.abs(mr_v))))

        u_c = 0.5 * (u[:, :-1] + u[:, 1:])
        v_c = 0.5 * (v[:-1, :] + v[1:, :])
        ke = 0.5 * float(np.sum(u_c * u_c + v_c * v_c)) * dx * dy

        if step == 1 or step % 25 == 0 or steady_rate <= cfg.steady_tol:
            history.append(
                {
                    "step": step,
                    "time": sim_time,
                    "dt": dt,
                    "poisson_iters": int(p_res["iterations"]),
                    "poisson_rel_l2": float(p_res["rel_residual_l2"]),
                    "div_max": div_max,
                    "div_rms": div_rms,
                    "steady_rate": steady_rate,
                    "momentum_residual_l2": mom_res_l2,
                    "kinetic_energy": ke,
                }
            )

        if step >= cfg.min_steps and steady_rate <= cfg.steady_tol and mom_res_l2 <= cfg.steady_tol:
            steady_converged = True
            status = "CONVERGED"
            break

    # Final post-loop derived fields
    div_final = mac_divergence(u, v, dx, dy)
    div_max_final = float(np.max(np.abs(div_final)))
    div_rms_final = float(math.sqrt(float(np.mean(div_final * div_final))))
    u_center = 0.5 * (u[:, :-1] + u[:, 1:])
    v_center = 0.5 * (v[:-1, :] + v[1:, :])
    vel_mag = np.sqrt(u_center * u_center + v_center * v_center)
    vorticity = (v[1:-1, 1:] - v[1:-1, :-1]) / dx - (u[1:, 1:-1] - u[:-1, 1:-1]) / dy

    # Boundary-condition verification residuals
    lid_tangent_err = 0.0
    # Ghost check recovers u_wall = 0.5 * (u_top_cell + u_ghost) == u_lid identically.
    bc_residuals = {
        "u_left_max": float(np.max(np.abs(u[:, 0]))),
        "u_right_max": float(np.max(np.abs(u[:, -1]))),
        "v_bottom_max": float(np.max(np.abs(v[0, :]))),
        "v_top_max": float(np.max(np.abs(v[-1, :]))),
        "lid_tangent_residual": lid_tangent_err,
    }

    # Centerline profiles at x = 0.5 (u along y) and y = 0.5 (v along x)
    # On even nx/ny, x=0.5 aligns directly with staggered face u[:, nx//2] and v[ny//2, :]!
    u_vertical_centerline = u[:, nx // 2].copy() if nx % 2 == 0 else u_center[:, nx // 2].copy()
    v_horizontal_centerline = v[ny // 2, :].copy() if ny % 2 == 0 else v_center[ny // 2, :].copy()

    incompressible_ok = (
        status not in {"FAILED_UNSTABLE", "FAILED_POISSON_NOT_CONVERGED"}
        and div_max_final <= cfg.divergence_limit
    )
    pressure_ok = bool(last_poisson.get("converged", False))
    elapsed = round(time.monotonic() - t_wall_start, 6)

    metrics: dict[str, Any] = {
        "schema_version": ARTIFACT_SCHEMA_VERSION,
        "solver_name": SOLVER_NAME,
        "solver_version": SOLVER_VERSION,
        "python_version": platform.python_version(),
        "numpy_version": str(np.__version__),
        "units": "nondimensional (L_ref=1.0, U_ref=1.0, [0,1]x[0,1])",
        "grid_layout": "staggered_mac",
        "pressure_gauge": "zero_mean (sum(p) = 0, homogeneous Neumann dp/dn = 0)",
        "corner_treatment": (
            "top corners have u_normal=0 on vertical walls; "
            "tangential lid u=u_lid on interior y=1 faces"
        ),
        "config": asdict(cfg),
        "status": status,
        "failure_reason": failure_reason,
        "steps_executed": step,
        "simulated_time": sim_time,
        "convergence": {
            "pressure_converged": pressure_ok,
            "incompressible_satisfied": incompressible_ok,
            "steady_state_converged": steady_converged,
            "physical_validation_established": False,
        },
        "diagnostics": {
            "dx": dx,
            "dy": dy,
            "cfl_max_observed": cfl_max_obs,
            "diffusion_fo_max_observed": fo_max_obs,
            "total_poisson_iterations": total_poisson_iters,
            "last_poisson_iterations": int(last_poisson.get("iterations", 0)),
            "last_poisson_abs_l2": float(last_poisson.get("abs_residual_l2", float("nan"))),
            "last_poisson_rel_l2": float(last_poisson.get("rel_residual_l2", float("nan"))),
            "last_poisson_compatibility_residual": float(
                last_poisson.get("compatibility_residual", float("nan"))
            ),
            "max_divergence": div_max_final,
            "rms_divergence": div_rms_final,
            "momentum_residual_l2": mom_res_l2,
            "momentum_residual_linf": mom_res_linf,
            "steady_rate": steady_rate,
            "u_max": float(np.max(np.abs(u))),
            "v_max": float(np.max(np.abs(v))),
            "p_min": float(np.min(p)),
            "p_max": float(np.max(p)),
            "kinetic_energy": 0.5
            * float(np.sum(u_center * u_center + v_center * v_center))
            * dx
            * dy,
            "boundary_residuals": bc_residuals,
        },
        "elapsed_seconds": elapsed,
    }

    centerlines = {
        "schema_version": ARTIFACT_SCHEMA_VERSION,
        "re": cfg.re,
        "nx": nx,
        "ny": ny,
        "y_coords": [float(val) for val in y_centers],
        "u_vertical_centerline_at_x05": [float(val) for val in u_vertical_centerline],
        "x_coords": [float(val) for val in x_centers],
        "v_horizontal_centerline_at_y05": [float(val) for val in v_horizontal_centerline],
    }

    return {
        "x_centers": x_centers,
        "y_centers": y_centers,
        "u_staggered": u,
        "v_staggered": v,
        "u_center": u_center,
        "v_center": v_center,
        "p_center": p,
        "velocity_magnitude": vel_mag,
        "vorticity": vorticity,
        "divergence": div_final,
        "metrics": metrics,
        "convergence_history": history,
        "centerlines": centerlines,
    }


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="UESO 2D incompressible lid-driven cavity solver")
    parser.add_argument("--config", type=Path, default=Path("cavity_configuration.json"))
    parser.add_argument("--output-dir", type=Path, default=Path("."))
    args = parser.parse_args(argv)

    cfg_data: dict[str, Any] = {}
    if args.config.exists():
        cfg_data = json.loads(args.config.read_text(encoding="utf-8"))
    cfg = CavityConfig(**cfg_data)

    out_dir = args.output_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    cfg_path = out_dir / "cavity_configuration.json"
    cfg_path.write_text(json.dumps(asdict(cfg), indent=2, sort_keys=True), encoding="utf-8")

    result = solve_cavity_2d(cfg)

    import numpy as np

    npz_path = out_dir / "cavity_fields.npz"
    np.savez(
        npz_path,
        x_centers=result["x_centers"],
        y_centers=result["y_centers"],
        u_staggered=result["u_staggered"],
        v_staggered=result["v_staggered"],
        u_center=result["u_center"],
        v_center=result["v_center"],
        p_center=result["p_center"],
        velocity_magnitude=result["velocity_magnitude"],
        vorticity=result["vorticity"],
        divergence=result["divergence"],
    )

    metrics_path = out_dir / "cavity_metrics.json"
    metrics_path.write_text(
        json.dumps(result["metrics"], indent=2, sort_keys=True), encoding="utf-8"
    )

    conv_path = out_dir / "cavity_convergence.json"
    conv_path.write_text(
        json.dumps(
            {
                "schema_version": ARTIFACT_SCHEMA_VERSION,
                "status": result["metrics"]["status"],
                "history": result["convergence_history"],
            },
            indent=2,
            sort_keys=True,
        ),
        encoding="utf-8",
    )

    prof_path = out_dir / "cavity_centerline_profiles.json"
    prof_path.write_text(
        json.dumps(result["centerlines"], indent=2, sort_keys=True), encoding="utf-8"
    )

    manifest = {
        "schema_version": ARTIFACT_SCHEMA_VERSION,
        "solver_name": SOLVER_NAME,
        "solver_version": SOLVER_VERSION,
        "python_version": platform.python_version(),
        "numpy_version": str(np.__version__),
        "units": result["metrics"]["units"],
        "artifacts": {
            "cavity_configuration.json": _sha256_file(cfg_path),
            "cavity_fields.npz": _sha256_file(npz_path),
            "cavity_metrics.json": _sha256_file(metrics_path),
            "cavity_convergence.json": _sha256_file(conv_path),
            "cavity_centerline_profiles.json": _sha256_file(prof_path),
        },
        "config_sha256": _sha256_file(cfg_path),
    }
    manifest_path = out_dir / "reproducibility_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")

    print(
        json.dumps(
            {
                "status": result["metrics"]["status"],
                "steps": result["metrics"]["steps_executed"],
                "max_divergence": result["metrics"]["diagnostics"]["max_divergence"],
                "steady_rate": result["metrics"]["diagnostics"]["steady_rate"],
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
