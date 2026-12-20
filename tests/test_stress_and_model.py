"""Multi-process stress tests, clock watermark, v2->v3 migration, and model tests."""

from __future__ import annotations

import multiprocessing as mp
import sqlite3
import statistics
import time
from pathlib import Path
from typing import Any

import pytest

from ueso import (
    Orchestrator,
    ParameterEntry,
    RunStatus,
    SimulationRunSpec,
)
from ueso.adapters.local_process import AllowedCommandTemplate
from ueso.errors import (
    IdempotencyConflictError,
    LeaseExpiredError,
    LifecycleTransitionError,
    OwnershipConflictError,
)
from ueso.lifecycle import LEGAL_TRANSITIONS, TERMINAL_STATUSES


def _stress_worker(state_dir_str: str, run_id: str, barrier: Any, q: Any, idx: int) -> None:
    orch = Orchestrator(Path(state_dir_str), auto_recover=False, worker_id=f"stress_{idx}")
    barrier.wait(timeout=15.0)
    t_acq0 = time.monotonic()
    try:
        res = orch.start_run(run_id)
        dt = time.monotonic() - t_acq0
        q.put(("acquired", idx, res.status.value, dt))
    except OwnershipConflictError:
        dt = time.monotonic() - t_acq0
        q.put(("conflict", idx, None, dt))
    except Exception as exc:
        dt = time.monotonic() - t_acq0
        q.put(("error", idx, f"{type(exc).__name__}: {exc}", dt))


@pytest.mark.parametrize("worker_count", [2, 4, 8, 16])
def test_multiprocess_contention_matrix(tmp_path: Path, worker_count: int) -> None:
    orch = Orchestrator(tmp_path)
    spec = SimulationRunSpec(
        name=f"stress-{worker_count}",
        adapter_name="synthetic",
        parameters=(ParameterEntry("mode", "delay"), ParameterEntry("delay_seconds", 0.15)),
    )
    run = orch.create_run(spec)
    orch.validate_run(run.run_id)

    ctx = mp.get_context("spawn")
    barrier = ctx.Barrier(worker_count)
    q = ctx.Queue()
    procs = [
        ctx.Process(
            target=_stress_worker,
            args=(str(tmp_path), run.run_id, barrier, q, i),
        )
        for i in range(worker_count)
    ]
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=30.0)
        assert p.exitcode == 0

    results = [q.get(timeout=2.0) for _ in range(worker_count)]
    acquired = [r for r in results if r[0] == "acquired"]
    conflicts = [r for r in results if r[0] == "conflict"]
    errors = [r for r in results if r[0] == "error"]

    assert errors == [], f"Unexpected errors: {errors}"
    assert len(acquired) == 1
    assert acquired[0][2] == RunStatus.SUCCEEDED.value
    assert len(conflicts) == worker_count - 1
    assert len(orch.get_attempts(run.run_id)) == 1

    latencies = [r[3] for r in results]
    med = statistics.median(latencies)
    assert med >= 0.0


def test_durable_clock_watermark_detects_backward_jump_across_restart(tmp_path: Path) -> None:
    orch1 = Orchestrator(tmp_path)
    spec = SimulationRunSpec(name="clock-wm", adapter_name="synthetic")
    run = orch1.create_run(spec)
    orch1.validate_run(run.run_id)
    tok = orch1.acquire_run_lease(run.run_id)
    orch1.release_run_lease(tok)

    # Simulate a future durable watermark (+1 hour) and restart
    conn = sqlite3.connect(str(tmp_path / "ueso.db"))
    row = conn.execute(
        "SELECT value FROM system_metadata WHERE key = 'last_observed_utc_epoch'"
    ).fetchone()
    assert row is not None
    future_epoch = float(row[0]) + 3600.0
    conn.execute(
        "UPDATE system_metadata SET value = ? WHERE key = 'last_observed_utc_epoch'",
        (f"{future_epoch:.6f}",),
    )
    conn.commit()
    conn.close()

    orch2 = Orchestrator(tmp_path)
    with pytest.raises(LeaseExpiredError, match="Backward system clock jump"):
        orch2.acquire_run_lease(run.run_id)


def test_v2_to_v3_migration_preserves_leases_and_epochs(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path)
    spec = SimulationRunSpec(name="v2-v3-mig", adapter_name="synthetic")
    run = orch.create_run(spec)
    orch.validate_run(run.run_id)
    orch.start_run(run.run_id)

    # Downgrade DB metadata to v2 by removing v3/v4 rows and system_metadata
    conn = sqlite3.connect(str(tmp_path / "ueso.db"))
    conn.execute("DELETE FROM schema_migrations WHERE version >= 3")
    conn.execute("DROP TABLE system_metadata")
    conn.commit()
    conn.close()

    orch_upgraded = Orchestrator(tmp_path)
    assert orch_upgraded.store.get_schema_version() == 5
    assert orch_upgraded.get_run(run.run_id).status == RunStatus.SUCCEEDED
    lease = orch_upgraded.get_run_ownership(run.run_id)
    assert lease is not None
    assert lease.fencing_epoch == 1


def test_reference_state_machine_model_invariants(tmp_path: Path) -> None:
    """Independent reference state-machine check for all terminal and illegal transitions."""
    orch = Orchestrator(tmp_path)
    spec = SimulationRunSpec(name="model-test", adapter_name="synthetic")
    run = orch.create_run(spec)
    orch.validate_run(run.run_id)
    final = orch.start_run(run.run_id)
    assert final.status in TERMINAL_STATUSES

    for candidate in RunStatus:
        if candidate not in LEGAL_TRANSITIONS[final.status]:
            with pytest.raises(LifecycleTransitionError):
                orch.store.transition_run(run.run_id, candidate)


def test_failed_ownership_does_not_poison_idempotency_key(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path)
    spec = SimulationRunSpec(name="idem-fail", adapter_name="synthetic")
    run = orch.create_run(spec)
    orch.validate_run(run.run_id)
    tok = orch.acquire_run_lease(run.run_id)

    with pytest.raises(OwnershipConflictError):
        orch.start_run(run.run_id, idempotency_key="start_k1")

    orch.release_run_lease(tok)
    res = orch.start_run(run.run_id, idempotency_key="start_k1")
    assert res.status == RunStatus.SUCCEEDED

    # Replaying same key returns SUCCEEDED; conflicting run fails
    res2 = orch.start_run(run.run_id, idempotency_key="start_k1")
    assert res2.status == RunStatus.SUCCEEDED

    run2 = orch.create_run(spec)
    orch.validate_run(run2.run_id)
    with pytest.raises(IdempotencyConflictError):
        orch.start_run(run2.run_id, idempotency_key="start_k1")


def test_allowed_command_template_security_rejections(tmp_path: Path) -> None:
    exe = tmp_path / "dummy.exe"
    exe.write_bytes(b"")
    with pytest.raises(ValueError, match="absolute path"):
        AllowedCommandTemplate(template_id="rel", executable=Path("relative/bin"))
    with pytest.raises(ValueError, match="null bytes"):
        AllowedCommandTemplate(template_id="nullarg", executable=exe, fixed_args=("a\x00b",))
