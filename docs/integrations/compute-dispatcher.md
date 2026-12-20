# Compute Dispatcher Integration (`icd 0.1.0rc1`)

- **Contract**: `ueso.interop.dispatcher` (`1.0.0`) — `ComputePlacementOutcome`.
- **Status**: **IMPLEMENTED AND TESTED (Live)** in `.venv-ecosystem` against real `icd 0.1.0rc1` (`icd.scheduler.Scheduler.submit`, `admit`, `finish`, and `CAPACITY_EXCEEDED` rejections); falls back to `PlacementProviderProtocol` in zero-dependency `.venv-verify`.
- **Boundary**: Placement never grants write authority over UESO SQLite persistence and never implies `RunStatus.SUCCEEDED`.
