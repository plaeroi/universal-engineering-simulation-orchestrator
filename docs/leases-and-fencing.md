# Leases and Fencing Tokens

## Schema & Invariants
- `run_leases` stores `lease_id`, `run_id`, `worker_id`, `worker_session_id`, `fencing_epoch`, `acquired_at`, `expires_at`, `last_heartbeat_at`, `status`.
- Partial unique index `idx_active_lease_per_run ON run_leases(run_id) WHERE status = 'ACTIVE'` enforces at most one active lease per run at the SQLite schema level.
- `acquire_run_lease` executes inside `BEGIN IMMEDIATE`, verifies `ACTIVE` worker session, checks `reconciliation_required == 0`, checks `status == READY`, and increments `fencing_epoch` monotonically.
- Every fenced write (`transition_run`, `create_attempt`, `update_attempt`, `register_artifact`, `save_provenance`, `release_run_lease`) validates `(lease_id, worker_session_id, fencing_epoch)` and `expires_at_epoch > sqlite_now` in the same `BEGIN IMMEDIATE` transaction.
- **Test Evidence**: `tests/test_multiprocess.py::test_fencing_epochs_increase_and_stale_token_writes_fail`.
