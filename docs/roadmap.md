# Roadmap

## Phase 1 (v0.1.0)
- Core typed contracts, strict lifecycle state machine, SQLite persistence, crash recovery, security boundaries, `synthetic` and `local-process` adapters, Python SDK, and CLI.

## Phase 2 (v0.2.0 – v0.2.2 — Current)
- Cross-process SQLite execution ownership, monotonic fencing epochs, worker sessions, supervised heartbeats, transactional schema migrations (v1 -> v3), durable clock watermark, process-identity-aware crash recovery, idempotency keys, adversarial multi-process/crash tests, and passing `ruff` + `mypy --strict` static analysis.

## Phase 3 (v0.3.0 – v0.3.7 — Current)
- Versioned plugin architecture, ordered 5-component ecosystem integration (`ewe 0.5.0 -> icd 0.1.0rc1 -> ueso 0.3.7 -> ueab 0.8.0 -> evve 0.6.0`), audited 1D Burgers & 2D staggered-MAC incompressible cavity solvers (`Re=100`, `16x16`/`32x32`/`64x64`), full-suite Python 3.11–3.14 qualification on Windows 11 (`90 passed, 1 skipped`), durable compute-reservation ownership and integration journaling, cross-process SQLite leases, monotonic fencing, and crash recovery.

## Phase 4 (Planned)
- Real external CFD/FEA solver execution (OpenFOAM / SU2) in Linux CI environments.
- CI execution across Linux and Python 3.11–3.14.
