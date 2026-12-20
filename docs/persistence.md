# Persistence Design

UESO uses Python's standard-library `sqlite3` (`ueso.persistence.RunStore`) stored at `<state_dir>/ueso.db`.

## SQLite Safety Settings

Every connection enables:
- `PRAGMA foreign_keys = ON`
- `PRAGMA journal_mode = WAL`
- `PRAGMA synchronous = FULL`
- `PRAGMA busy_timeout = 5000`

## Schema

- `runs`: Run specification JSON, canonical `spec_digest`, current `status`, `owner_token`, `cancellation_requested`, `last_error_json`, `synthetic`.
- `attempts`: Per-attempt status, timestamps, `exit_code`, `worker_pid`, `owner_token`, `error_json`.
- `events`: Immutable state-transition log with `UNIQUE(run_id, sequence_number)`.
- `artifacts`: Registered `ArtifactManifest` records with SHA-256 and byte size.
- `provenance`: JSON-serialized `ProvenanceRecord` per `(run_id, attempt_number)`.

No `pickle` or arbitrary Python object serialization is used anywhere.
