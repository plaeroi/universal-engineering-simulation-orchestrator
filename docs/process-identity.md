# Process Identity & Reconciliation

- `ProcessIdentity` records `pid`, `pgid`, `executable`, `launch_timestamp`, `worker_session_id`, `attempt_id`, and best-effort `process_create_time` (Windows `GetProcessTimes` creation `FILETIME`).
- `probe_process_identity()` never terminates an unrelated OS process when PID reuse cannot be ruled out.
- On POSIX or when `process_create_time` cannot be verified for a live PID, the probe returns `PROCESS_AMBIGUOUS`, blocking unsafe automatic relaunch until operator reconciliation.
- **Test Evidence**: `tests/test_races_and_recovery.py::test_ambiguous_process_blocks_unsafe_relaunch_until_reconciled`.
