# Plugin Security Model

## Threat Model & Trust Levels
- **Trust Levels**: `BUILTIN`, `TRUSTED_LOCAL`, `UNTRUSTED_DISCOVERED`, `DISABLED`.
- Disk discovery **always** downgrades manifests to `UNTRUSTED_DISCOVERED`, even if the JSON claims `BUILTIN` or `TRUSTED_LOCAL`.

## Default-Deny Execution
- External bridges (`org.ueso.local-process`, `org.ueso.generic-process`, `org.ueso.openfoam`, `org.ueso.su2`) and discovered manifests cannot execute until an explicit `ExecutionAuthorization` is registered.
- Never invokes a shell (`shell=False`), never accepts arbitrary executable paths from run specs, and strips `os.environ` to `allowed_env_vars`.

## Filesystem & TOCTOU Limitations
- Discovery rejects symlinked directories, symlinked manifests, oversized manifests (`> 256 KiB`), duplicate JSON keys, and non-finite numbers.
- `PluginRegistry.resolve_for_execution()` revalidates canonical executable paths and optional `expected_executable_sha256` immediately before launch.
- **Residual OS Limitation**: User-space TOCTOU checks reduce but cannot eliminate kernel-level race conditions between pre-launch verification and `exec`/`CreateProcess`.
