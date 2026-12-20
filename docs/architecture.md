# UESO Architecture

## Overview

UESO v0.1.0 is organized into a layered, dependency-free (standard-library) core package under `src/ueso/`:

1. **Contracts (`ueso.contracts`)**: Immutable, schema-versioned (`1.0.0`) dataclasses representing runs, specs, adapters, attempts, events, artifacts, errors, and provenance.
2. **Security (`ueso.security`)**: Strict JSON parsing (duplicate-key, non-finite, size, and depth rejection), bounded identifiers/strings, and path confinement.
3. **Lifecycle (`ueso.lifecycle`)**: Legal state transition matrix (`LEGAL_TRANSITIONS`) rejecting invalid transitions.
4. **Persistence (`ueso.persistence`)**: Transactional SQLite store (`RunStore`) managing runs, attempts, monotonic event sequences, artifact manifests, and provenance.
5. **Adapters (`ueso.adapters`)**: Stable `SolverAdapter` protocol with `DeterministicSyntheticAdapter` and `RestrictedLocalProcessAdapter`.
6. **Artifacts & Provenance (`ueso.artifacts`, `ueso.provenance`)**: Integrity-verified artifact collection and secret-free execution provenance.
7. **Orchestrator (`ueso.orchestrator`)**: Single-process execution supervisor handling validation, ownership acquisition, retries, monotonic timeouts, cancellation precedence, and crash recovery.
8. **SDK & CLI (`ueso.sdk`, `ueso.cli`)**: Public Python API and `argparse`-based CLI.

## Concurrency & Ownership Model

Phase 1 operates as a **single local orchestrator process**:
- Execution ownership is acquired atomically in SQLite (`BEGIN IMMEDIATE` checking `status == READY` and `owner_token IS NULL`).
- An in-memory `RLock` and active-execution map prevent duplicate concurrent starts within the process.
- Multi-process and distributed orchestration are explicitly unsupported in Phase 1.
