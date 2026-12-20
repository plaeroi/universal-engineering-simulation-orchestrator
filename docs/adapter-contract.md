# Adapter Contract

All adapters implement the `SolverAdapter` protocol (`ueso.adapters.base`):

- `describe() -> SolverAdapterDescriptor`: Returns adapter name, version, capabilities, OS support, availability, and `synthetic` flag.
- `validate(run_spec) -> None`: Validates spec parameters before execution; raises `AdapterValidationError` or `UnsupportedAdapterError`.
- `prepare(run_context) -> None`: Prepares the isolated workspace directory.
- `launch(run_context) -> RunHandle`: Starts execution and returns an opaque `RunHandle`.
- `poll(run_handle) -> PollResult`: Non-blocking status check returning `finished`, `exit_code`, and optional `RunError`.
- `cancel(run_handle) -> None`: Requests cancellation of the active execution.
- `collect(run_context) -> tuple[CollectedArtifactSpec, ...]`: Declares workspace-relative artifacts for UESO to validate, hash, and register.
- `cleanup(run_context) -> None`: Best-effort post-run cleanup.

## Phase 1 Adapters

1. **`synthetic` (`DeterministicSyntheticAdapter`)**: Simulates success, failure, transient retryable failures, delays, timeouts, and deterministic artifacts without invoking external binaries. All outputs are marked `"synthetic": true`.
2. **`local-process` (`RestrictedLocalProcessAdapter`)**: Disabled (`UNSUPPORTED`) by default unless an administrator explicitly configures `AllowedCommandTemplate` entries with absolute executable paths, fixed arguments, and an environment variable allowlist. Never invokes a shell.
