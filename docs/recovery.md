# Crash Recovery

On `Orchestrator` initialization (`auto_recover=True`), `recover_interrupted_runs()` inspects all persisted nonterminal runs:

1. Runs in `PREPARING`, `RUNNING`, or `COLLECTING` whose `owner_token` is not owned by the current process are marked `INTERRUPTED` (along with their active `RunAttempt`), and `owner_token` is cleared.
2. Runs in `VALIDATING` are marked `FAILED` (`VALIDATION_INTERRUPTED`).
3. Runs in `CREATED` or `READY` remain untouched and can be validated/started normally.
4. Original event history is strictly preserved; recovery appends a new monotonic event with `actor="recovery"`.
5. UESO **never** blindly relaunches unknown external processes on restart. Users or callers may inspect `INTERRUPTED` runs and explicitly call `retry_run(run_id)` if `max_attempts` permits.
