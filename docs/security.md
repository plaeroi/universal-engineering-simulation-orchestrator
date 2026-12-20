# Security Model

UESO enforces defense-in-depth across inputs, execution, and artifact collection:

- **Strict JSON Parsing**: Rejects duplicate keys, `NaN`/`Infinity`/`-Infinity`, null bytes, oversized payloads (`> 1 MiB`), and excessive nesting depth (`> 16`).
- **Bounded Contracts**: Identifiers, strings, arrays, resource requests, retry bounds, and timeouts are strictly bounded at construction time.
- **No Arbitrary Execution**: No `eval`, `exec`, `pickle`, or `shell=True`. `RestrictedLocalProcessAdapter` requires administrator-configured `AllowedCommandTemplate`s and strips `os.environ` by default.
- **Workspace & Artifact Confinement**: `resolve_safe_relative_path()` rejects absolute paths, drive prefixes, `..` traversal, and symlinks. `collect_artifact()` verifies regular files, enforces size limits, and re-stats files after SHA-256 hashing to detect concurrent modification.
- **Secret-Free Provenance**: Provenance records platform and Python version without capturing environment variables or credentials.
