# Concurrency Testing

- `tests/test_multiprocess.py` uses real `multiprocessing.get_context("spawn")` OS processes synchronized with `Barrier` and `Queue` (Windows-compatible).
- Verifies 2-worker and 10-worker contention on a single run, monotonic fencing epochs, stale-token write rejection, heartbeat renewal, expired-lease rejection, and non-interruption of active owners.
- `tests/test_races_and_recovery.py` verifies terminal cancellation idempotency, idempotency-key replay/conflict rejection, and ambiguous-process recovery blocking.
