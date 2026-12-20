# Ecosystem Integration Architecture

UESO v0.3.1 introduces `src/ueso/integrations/` with zero hard runtime dependencies:

- **UESO** remains the authoritative owner of simulation run state, SQLite leases, fencing epochs, crash recovery, and artifact SHA-256 registration.
- **Workflow Engine (`ewe`)**: `WorkflowEngineIntegration` maps `(workflow_id, task_id)` deterministically to `run_id`, enforces spec-digest conflict rejection, and uses `idempotency_key` to prevent duplicate attempts.
- **Compute Dispatcher (`icd`)**: `ComputeDispatcherIntegration` translates `RunResources` to `icd.contracts.ResourceRequest` when `icd` + `pydantic` are importable, or delegates to an explicit `PlacementProviderProtocol` test double.
- **Artifact Bridge (`ueab`)**: `ArtifactBridgeIntegration` re-verifies SHA-256 integrity on disk and validates via `ueab.contracts.Checksum` when `ueab` is importable.
- **EVVE (`evve`)**: `EVVEIntegration` constructs `evve.contracts.datasets.VerificationDataset`, `VerificationCase`, and `TolerancePolicy`, invoking `evve.core.engine.verify_case()`. Execution `SUCCEEDED` never implies EVVE `PASS`.
