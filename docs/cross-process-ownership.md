# Cross-Process Execution Ownership

## Scope & Guarantee
- **Scope**: Multiple local UESO worker processes sharing a single SQLite database (`ueso.db`).
- **Central Invariant**: At most one currently authorized owner (`worker_session_id` + monotonic `fencing_epoch`) may perform UESO-controlled state mutations for a given `run_id`.
- **Assumptions**: Workers share a local filesystem supporting SQLite WAL locking (network filesystems such as NFS/SMB are unsupported for SQLite WAL).
- **Supported Platforms**: Windows, Linux, macOS (single-host local SQLite).
- **Unsupported Cases**: Distributed multi-host orchestration; exactly-once guarantees for arbitrary external solver binaries.
- **Test Evidence**: `tests/test_multiprocess.py` (`test_two_real_processes_race_for_one_run`, `test_ten_real_processes_contend_for_one_run`).
