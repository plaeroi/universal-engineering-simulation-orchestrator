# Crash Recovery v0.2.0

## Algorithm
1. `recover_interrupted_runs()` reads all nonterminal runs (`ACTIVE_STATUSES`).
2. Inspects `run_leases` for `run_id`. If an `ACTIVE` lease is not past its SQLite TTL, classifies `ACTIVE_OWNER` and **does not interrupt**.
3. If the lease is `EXPIRED` or missing, inspects the latest `RunAttempt`'s `ProcessIdentity` via `probe_process_identity()`.
4. If the process is `PROCESS_ALIVE` or `PROCESS_AMBIGUOUS`, marks the run `INTERRUPTED` with `reconciliation_required = 1` (`MANUAL_RECONCILIATION_REQUIRED`) and blocks automatic/explicit retry until `reconcile_run(..., resolve_ambiguous=True)`.
5. If no process was launched or `PROCESS_MISSING`, marks `INTERRUPTED` (`RECOVERABLE`, `safe_to_retry = True`).
6. Recovery is idempotent: repeated invocations do not duplicate events or `RecoveryDecision` rows.
- **Test Evidence**: `tests/test_races_and_recovery.py`, `tests/test_multiprocess.py::test_active_owner_not_interrupted_by_recovery`.
