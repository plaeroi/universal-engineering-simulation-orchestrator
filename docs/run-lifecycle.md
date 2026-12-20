# Run Lifecycle

## States

| State | Category | Description |
|---|---|---|
| `CREATED` | Initial | Run spec persisted, workspace allocated. |
| `VALIDATING` | Active | Spec is being validated against the target adapter. |
| `READY` | Queued | Spec validated; eligible for `start_run()`. |
| `PREPARING` | Active | Adapter `prepare()` is executing. |
| `RUNNING` | Active | Adapter `launch()`/`poll()` supervision loop is active. |
| `COLLECTING` | Active | Adapter `collect()` and artifact hashing are running. |
| `SUCCEEDED` | Terminal | Execution and artifact collection completed. |
| `FAILED` | Retryable Terminal | Validation, execution, or artifact error occurred. |
| `CANCELLED` | Terminal | Run cancelled by user/system; never retried. |
| `TIMED_OUT` | Retryable Terminal | Monotonic phase timeout exceeded. |
| `INTERRUPTED` | Retryable Terminal | Active run interrupted by orchestrator restart/crash. |
| `UNSUPPORTED` | Terminal | Adapter unknown, unavailable, or unconfigured. |

## Legal Transition Matrix

- `CREATED` -> `VALIDATING`, `CANCELLED`, `UNSUPPORTED`
- `VALIDATING` -> `READY`, `FAILED`, `CANCELLED`, `UNSUPPORTED`
- `READY` -> `PREPARING`, `CANCELLED`
- `PREPARING` -> `RUNNING`, `FAILED`, `CANCELLED`, `TIMED_OUT`, `INTERRUPTED`
- `RUNNING` -> `COLLECTING`, `FAILED`, `CANCELLED`, `TIMED_OUT`, `INTERRUPTED`
- `COLLECTING` -> `SUCCEEDED`, `FAILED`, `CANCELLED`, `TIMED_OUT`, `INTERRUPTED`
- `FAILED`, `TIMED_OUT`, `INTERRUPTED` -> `READY` (only via explicit retry within `max_attempts`)
- `SUCCEEDED`, `CANCELLED`, `UNSUPPORTED` -> *(no outgoing transitions)*

Every transition is persisted atomically with a UTC timestamp and a strictly monotonic per-run `sequence_number`.
