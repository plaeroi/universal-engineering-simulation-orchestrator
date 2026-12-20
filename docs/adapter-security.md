# Adapter Security

- `SolverAdapter` protocol is preserved with optional `ProcessIdentity` and `attempt_id`/`worker_session_id` context metadata.
- `RestrictedLocalProcessAdapter` remains disabled (`UNSUPPORTED`) by default unless administrator-configured `AllowedCommandTemplate` entries are provided.
- Never invokes a shell (`shell=False`), never accepts executable paths or raw arguments from simulation JSON, strips `os.environ` by default, and enforces output capture size limits (`256 KiB`).
- Artifact registration is fenced by `FencingToken` and confined to the run workspace without traversal or symlinks.
- **Test Evidence**: `tests/test_artifacts_and_cli.py`, `tests/test_contracts_and_security.py`.
