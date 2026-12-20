# Heartbeat Policy & Clock Model

## Clock Model
- SQLite is the authoritative shared clock for lease acquisition and expiration (`(julianday('now') - 2440587.5) * 86400.0`).
- Local phase timeouts (`prepare`, `run`, `collect`) use `time.monotonic()` within the owning process and are never compared across processes.
- **Limitation**: Large backward system clock jumps (`> 5.0s` relative to `last_heartbeat_epoch` or the durable `system_metadata.last_observed_utc_epoch` watermark across restarts) are detected and fail closed (`LeaseExpiredError`).

## Heartbeat Renewal
- `LeasePolicy` enforces `0 < heartbeat_interval_seconds < lease_duration_seconds` and finite bounds.
- `HeartbeatSupervisor` runs a single bounded background thread per active run execution, renewing the lease without blocking adapter polling.
- Expired leases cannot be resurrected by `renew_run_lease`; they are marked `EXPIRED` and raise `LeaseExpiredError`, causing `HeartbeatSupervisor` to set `ownership_lost_event` and halt execution.
- **Test Evidence**: `tests/test_multiprocess.py::test_heartbeat_renewal_and_expired_lease_rejection`.
