# Changelog

All notable changes to this project will be documented in this file.

## [0.3.7] - 2026-12-16

### Added & Verified
- Added deterministic 2D incompressible Navier-Stokes staggered-MAC lid-driven cavity solver (`src/ueso/solvers/cavity_2d.py`) with compatible divergence/gradient/Neumann-Laplacian operators, matrix-free DCT-II preconditioned Conjugate Gradient Poisson solver (zero-mean gauge & exact compatibility residual), explicit stability bounds, steady-state stopping criteria, and centerline profiles (`16x16`, `32x32`, `64x64` at `Re=100` verified `CONVERGED` with post-projection `max_divergence ~ 1e-15`).
- Added `EVVEIntegration.verify_numeric_output(..., absolute_tolerance=...)` (`ComparisonMode.ABSOLUTE`) and `run_scientific_cavity_workflow()` (`EWE -> ICD -> UESO(RestrictedLocalProcessAdapter) -> UEAB -> EVVE`) validating 6 versioned cavity artifacts (`allow_pickle=False` `.npz` checks) and distinguishing process exit `SUCCEEDED` from EVVE/steady scientific `PASS`/`FAIL`.
- Closed all 14 ecosystem test skips across Python `3.11.16`, `3.12.14`, and `3.13.15` (`90 passed, 1 skipped` on all 4 versions `3.11`–`3.14`).
- Added `docs/audits/v0.3.7-{architecture,numerical-methods,pressure-projection,cavity-benchmark,scientific-verification,security-review,qualification}.md`.

## [0.3.6] - 2026-12-16

### Audited, Corrected & Verified
- Resolved the v0.3.5 error norm ordering discrepancy (`L1 > L2 > Linf`) by separating normalized discrete norms (`(1/N) * sum(|e_i|)`, `sqrt((1/N) * sum(e_i^2))`, `max(|e_i|)`) in `errors` from domain-integrated $L^p([0, 2\pi))$ norms in `integral_errors` (`burgers_metrics.json` schema `2.0.0`, `reproducibility_manifest.json` schema `2.0.0`).
- Separated discrete RK4 telescoping balance residual (`discrete_rk4_balance_residual`) from physical analytical mass discrepancy (`mass_error_vs_analytical`) in `burgers_metrics.json`.
- Hardened `.npz` loading in `run_scientific_burgers_workflow()` with `allow_pickle=False`, explicit array shape/dtype/finiteness validation, and `BurgersConfig.validate()` non-finite parameter rejection.
- Independently verified manufactured forcing $S(x, t)$ against 4th-order finite differences (`max diff = 4.21e-9`) and measured 4th-order RK4 temporal convergence (`p_t = 4.0034, 4.0017, 4.0008`).
- Executed the full compatible `pytest -q` suite across Python `3.11.16`, `3.12.14`, `3.13.15` (`72 passed, 15 skipped`), and `3.14.3` (`86 passed, 1 skipped`).

## [0.3.5] - 2026-12-15

### Added & Verified
- Added isolated deterministic 1D viscous Burgers reference solver (`src/ueso/solvers/burgers_1d.py`) with conservative central advection, central diffusion, RK4 time integration, linear CFL/diffusive stability bounds, manufactured periodic solution, L1/L2/L-infinity norms, mesh/time-step refinement study (observed spatial order `p ~ 2.0`), and discrete balance residual (`~1e-16`).
- Extended `RestrictedLocalProcessAdapter.collect()` to collect path-validated `expected_outputs` alongside `stdout.log` and `stderr.log`.
- Added `run_scientific_burgers_workflow()` (`EWE -> ICD -> UESO(RestrictedLocalProcessAdapter) -> UEAB -> EVVE`) with real EVVE PASS/FAIL numerical verification and durable `integration_journal` persistence.
- Qualified UESO across Python `3.11.16`, `3.12.14`, `3.13.15` (via `uv` isolated venvs), and `3.14.3` on Windows 11.
- Added `docs/audits/v0.3.5-{platform-qualification,solver-capabilities,scientific-verification,security-review,qualification}.md`.

## [0.3.4] - 2026-12-15

### Fixed & Hardened
- Upgraded SQLite schema to v5 (`compute_reservations` and `integration_journal`) with `ComputeReservationRecord`, `ReservationState`, and `IntegrationJournalRecord`.
- Implemented `ComputeDispatcherIntegration.reserve_durable()`, `release_durable()`, and `reconcile_reservations()` with fencing checks, double-release prevention, and honest `RECONCILIATION_REQUIRED` reporting when external in-memory scheduler state is lost across process termination.
- Updated `WorkflowEngineIntegration` and `run_end_to_end_integration()` so EWE `execute_plan()` genuinely orchestrates `ICD -> UESO -> UEAB -> EVVE`, while keeping EVVE scientific verdicts independent (`require_scientific_acceptance`).
- Added durable SQLite integration journaling across restarts, abrupt child-process `kill()` crash tests, `CRASH-R01` through `CRASH-R10`, and v0.3.4 audit documentation.

## [0.3.3] - 2026-12-15

### Fixed & Hardened
- Enforced true `EWE -> ICD -> UESO -> UEAB -> EVVE` execution ordering in `run_end_to_end_integration()`, ensuring compute admission precedes solver launch (`ComputeAdmissionRejectedError` blocks execution when capacity is insufficient).
- Added `ComputeDispatcherIntegration.reserve_placement()` and `release_placement()` with `try ... finally` cleanup so ICD capacity reservations never leak on completion or failure.
- Added monotonic `IntegrationTraceEvent` sequence reporting to `EndToEndWorkflowReport`.
- Added execution integrity, shared-capacity contention, and reservation-release tests (`tests/test_execution_integrity_v33.py`) and v0.3.3 architecture/failure/qualification audits.

## [0.3.2] - 2026-12-15

### Added & Verified
- Live `WorkflowEngineIntegration` executing real `ewe 0.5.0` (`WorkflowDefinition` -> `compile_execution_plan` -> `execute_plan`).
- Live `ComputeDispatcherIntegration` executing real `icd 0.1.0rc1` (`icd.scheduler.Scheduler.submit`, `admit`, `finish`, and `CAPACITY_EXCEEDED` handling).
- Complete 5-component live end-to-end test (`EWE -> ICD -> UESO -> UEAB -> EVVE`) in `.venv-ecosystem` (`tests/test_live_ecosystem_v32.py`).
- Optional `[ecosystem]` dependency group (`pydantic>=2.8,<3.0`, `numpy>=1.26,<3.0`) in `pyproject.toml`.
- Added `docs/audits/v0.3.2-{live-integration,compatibility-matrix,failure-matrix,security-review}.md`.

## [0.3.1] - 2026-12-15

### Added
- Real ecosystem integration package (`src/ueso/integrations/`) connecting UESO to `evve 0.6.0` (`evve.core.engine.verify_case`) and `ueab 0.8.0` (`ueab.contracts.Checksum`), plus versioned boundary adapters for `ewe 0.5.0` and `icd 0.1.0rc1`.
- End-to-end deterministic workflow runner (`run_end_to_end_integration`) with explicit `real_components` vs `mocked_components` reporting.
- Read-only 10-repository ecosystem inventory and integration documentation under `docs/integrations/` and `docs/audits/v0.3.1-integration-verification.md`.

## [0.3.0] - 2026-12-15

### Added
- Versioned plugin architecture (`src/ueso/plugins/`): `PluginManifest` (`1.0.0`), `PluginCapability`, `PluginTrustLevel`, `PluginRegistryState`, `FailureCategory`, `SolverInputContract`, `SolverOutputContract`, and `ExecutionAuthorization`.
- Read-only, filesystem-safe plugin manifest discovery (`discover_manifests_in_dir`, `load_plugin_manifest_file`) that never imports or executes plugin code.
- Thread-safe `PluginRegistry` with SemVer API compatibility negotiation, duplicate-ID conflict rejection, default-deny execution authorization, and pre-launch SHA-256 executable revalidation.
- Built-in reference plugins & solver bridges: `org.ueso.synthetic`, `org.ueso.local-process`, `org.ueso.reference-mock` (`DeterministicMockSolverAdapter`), `org.ueso.generic-process` (`GenericExternalProcessBridge`), `org.ueso.openfoam` (`OpenFOAMBridge`), and `org.ueso.su2` (`SU2Bridge`).
- Optional ecosystem interoperability contracts (`src/ueso/interop.py`) for Workflow Engine, Compute Dispatcher, Artifact Bridge, and EVVE.
- SQLite schema v4 (`plugin_manifests`, `plugin_authorizations`, `run_plugin_bindings`) with transactional migration from v1/v2/v3.
- Plugin-aware CLI (`ueso plugins {list,inspect,validate,capabilities,doctor}`, `ueso solvers {list,inspect}`) and SDK exports.

## [0.2.2] - 2026-12-14

### Verified & Hardened
- Passed `ruff check .` (0 errors) and `ruff format --check .` (`46 files already formatted`) using `ruff 0.17.7`.
- Passed `mypy --strict src/ueso` (`0 issues in 18 source files`) using `mypy 2.4.1`, resolving 12 strict type-narrowing and platform-guard issues.
- Replaced dynamic SQL `IN (...)` placeholder formatting in `RunStore.list_nonterminal_runs()` with static parameterized SQL (`S608` clean).
- Replaced `try/except/pass` blocks with `contextlib.suppress(...)` (`SIM105`/`S110` clean).
- Hardened `.github/workflows/ci.yml` with least-privilege `permissions: contents: read`, `ruff format --check .`, and `python -m build`.
- Recorded full qualification evidence in `docs/audits/v0.2.2-release-qualification.md`.

## [0.2.1] - 2026-12-14

### Fixed & Hardened
- Added durable SQLite clock watermark (`system_metadata`, schema v3) to detect backward system clock jumps across process restarts.
- Added atomic `RunStore.prepare_retry_atomically()` inside `BEGIN IMMEDIATE` to eliminate retry pre-check races.
- Linked `run_leases.attempt_id` during `create_attempt()`.
- Added null-byte and identifier validation to `AllowedCommandTemplate`.
- Added 18-point crash-injection matrix (`tests/test_crash_matrix.py`), 2/4/8/16-worker stress tests and reference state-machine model tests (`tests/test_stress_and_model.py`), and independent verification ledger (`docs/audits/v0.2.0-independent-verification.md`).

## [0.2.0] - 2026-12-14

### Added
- Cross-process SQLite execution ownership (`run_leases`, `worker_sessions`) with `BEGIN IMMEDIATE` atomic lease acquisition and partial unique active-lease constraint.
- Monotonic per-run `fencing_epoch` tokens (`FencingToken`, `LeaseToken`) enforced on all state transitions, attempt updates, artifact registrations, and provenance writes.
- Supervised background `HeartbeatSupervisor` with SQLite-authoritative TTL renewal and backward-clock-jump fail-closed detection.
- Versioned SQLite schema migration (`v1 -> v2`) preserving legacy v0.1.0 data and failing closed on corrupted or unsupported future schemas.
- `ProcessIdentity` capture and `probe_process_identity()` for safe crash recovery (`MANUAL_RECONCILIATION_REQUIRED` for ambiguous/alive processes).
- Idempotency keys (`idempotency_keys`) for `start_run`, `retry_run`, and `cancel_run`.
- SDK additions (`register_worker`, `acquire_run_lease`, `renew_run_lease`, `release_run_lease`, `get_run_ownership`, `reconcile_run`, `list_worker_sessions`, `get_recovery_evidence`).
- CLI additions (`workers list/status`, `runs ownership/reconcile/recovery`, `doctor --concurrency`).
- Multi-process `spawn` tests, migration tests, race/recovery tests, and v0.1.0 audit report.

## [0.1.0] - 2026-12-14

### Added
- Initial UESO foundation: core contracts, 12-state lifecycle, `synthetic` and `local-process` adapters, SQLite persistence, artifact integrity, provenance, SDK, and CLI.
