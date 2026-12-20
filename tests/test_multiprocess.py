"""Adversarial multi-process tests using real spawned OS processes."""

from __future__ import annotations

import multiprocessing as mp
import os
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from ueso import (
    LeasePolicy,
    Orchestrator,
    ParameterEntry,
    RunStatus,
    SimulationRunSpec,
)
from ueso.artifacts import collect_artifact
from ueso.errors import LeaseExpiredError, OwnershipConflictError, StaleFencingTokenError


def _worker_race_start(
    state_dir_str: str,
    run_id: str,
    barrier: Any,
    result_queue: Any,
    worker_idx: int,
) -> None:
    orch = Orchestrator(
        Path(state_dir_str),
        auto_recover=False,
        worker_id=f"mp_worker_{worker_idx}",
    )
    barrier.wait(timeout=10.0)
    try:
        res = orch.start_run(run_id)
        result_queue.put(("acquired", os.getpid(), res.status.value))
    except OwnershipConflictError:
        result_queue.put(("conflict", os.getpid(), None))
    except Exception as exc:
        result_queue.put(("error", os.getpid(), f"{type(exc).__name__}: {exc}"))


def _worker_concurrent_startup(
    state_dir_str: str, barrier: Any, result_queue: Any, idx: int
) -> None:
    barrier.wait(timeout=10.0)
    try:
        orch = Orchestrator(Path(state_dir_str), auto_recover=True, worker_id=f"boot_{idx}")
        result_queue.put(("ok", orch.store.get_schema_version()))
    except Exception as exc:
        result_queue.put(("err", f"{type(exc).__name__}: {exc}"))


def test_two_real_processes_race_for_one_run(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path)
    spec = SimulationRunSpec(
        name="mp-race-2",
        adapter_name="synthetic",
        parameters=(ParameterEntry("mode", "delay"), ParameterEntry("delay_seconds", 0.2)),
    )
    run = orch.create_run(spec)
    orch.validate_run(run.run_id)

    ctx = mp.get_context("spawn")
    barrier = ctx.Barrier(2)
    q = ctx.Queue()
    procs = [
        ctx.Process(target=_worker_race_start, args=(str(tmp_path), run.run_id, barrier, q, i))
        for i in range(2)
    ]
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=15.0)
        assert p.exitcode == 0

    results = [q.get(timeout=2.0) for _ in range(2)]
    acquired = [r for r in results if r[0] == "acquired"]
    conflicts = [r for r in results if r[0] == "conflict"]
    assert len(acquired) == 1
    assert acquired[0][2] == RunStatus.SUCCEEDED.value
    assert len(conflicts) == 1
    assert len(orch.get_attempts(run.run_id)) == 1


def test_ten_real_processes_contend_for_one_run(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path)
    spec = SimulationRunSpec(
        name="mp-race-10",
        adapter_name="synthetic",
        parameters=(ParameterEntry("mode", "delay"), ParameterEntry("delay_seconds", 0.25)),
    )
    run = orch.create_run(spec)
    orch.validate_run(run.run_id)

    ctx = mp.get_context("spawn")
    n = 10
    barrier = ctx.Barrier(n)
    q = ctx.Queue()
    procs = [
        ctx.Process(target=_worker_race_start, args=(str(tmp_path), run.run_id, barrier, q, i))
        for i in range(n)
    ]
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=20.0)
        assert p.exitcode == 0

    results = [q.get(timeout=2.0) for _ in range(n)]
    acquired = [r for r in results if r[0] == "acquired"]
    conflicts = [r for r in results if r[0] == "conflict"]
    assert len(acquired) == 1, f"Unexpected results: {results}"
    assert len(conflicts) == 9, f"Unexpected results: {results}"

    events = orch.get_run_events(run.run_id)
    assert [e.sequence_number for e in events] == list(range(1, len(events) + 1))


def test_concurrent_multiprocess_startup_migration(tmp_path: Path) -> None:
    ctx = mp.get_context("spawn")
    n = 4
    barrier = ctx.Barrier(n)
    q = ctx.Queue()
    procs = [
        ctx.Process(target=_worker_concurrent_startup, args=(str(tmp_path), barrier, q, i))
        for i in range(n)
    ]
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=15.0)
        assert p.exitcode == 0

    results = [q.get(timeout=2.0) for _ in range(n)]
    assert all(r == ("ok", 5) for r in results)


def test_fencing_epochs_increase_and_stale_token_writes_fail(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path)
    spec = SimulationRunSpec(name="fence-test", adapter_name="synthetic")
    run = orch.create_run(spec)
    orch.validate_run(run.run_id)

    sess_a = orch.register_worker()
    sess_b = orch.register_worker()

    token1 = orch.acquire_run_lease(run.run_id, sess_a.session_id)
    assert token1.fencing_epoch == 1

    # Expire lease 1 deterministically and let Worker B acquire epoch 2
    orch.store.expire_lease_for_test(token1.lease_id)
    token2 = orch.acquire_run_lease(run.run_id, sess_b.session_id)
    assert token2.fencing_epoch == 2

    # Stale Worker A cannot transition run, update attempt, or register artifacts
    with pytest.raises(StaleFencingTokenError):
        orch.store.transition_run(
            run.run_id,
            RunStatus.PREPARING,
            fencing_token=token1.fencing_token,
        )

    ws = Path(run.workspace_path)
    fake_art = ws / "stale.txt"
    fake_art.write_text("stale", encoding="utf-8")
    manifest = collect_artifact(
        workspace_dir=ws,
        relative_path="stale.txt",
        run_id=run.run_id,
        attempt_number=1,
        adapter_name="synthetic",
        artifact_type="text",
        synthetic=True,
    )
    with pytest.raises(StaleFencingTokenError):
        orch.store.register_artifact(manifest, fencing_token=token1.fencing_token)

    # Worker B with epoch 2 succeeds
    orch.store.transition_run(
        run.run_id,
        RunStatus.PREPARING,
        fencing_token=token2.fencing_token,
    )


def test_heartbeat_renewal_and_expired_lease_rejection(tmp_path: Path) -> None:
    # Allow for Windows filesystem stalls while still requiring a real renewal.
    policy = LeasePolicy(lease_duration_seconds=2.0, heartbeat_interval_seconds=0.2)
    orch = Orchestrator(tmp_path, lease_policy=policy)
    spec = SimulationRunSpec(
        name="hb-long-sim",
        adapter_name="synthetic",
        parameters=(ParameterEntry("mode", "delay"), ParameterEntry("delay_seconds", 2.5)),
    )
    run = orch.create_run(spec)
    orch.validate_run(run.run_id)
    with patch.object(orch.store, "renew_run_lease", wraps=orch.store.renew_run_lease) as renew:
        final = orch.start_run(run.run_id)
    renew.assert_called()
    assert final.status == RunStatus.SUCCEEDED

    # Explicit expired lease cannot be renewed
    run2 = orch.create_run(spec)
    orch.validate_run(run2.run_id)
    tok = orch.acquire_run_lease(run2.run_id)
    orch.store.expire_lease_for_test(tok.lease_id)
    with pytest.raises(LeaseExpiredError):
        orch.renew_run_lease(tok)


def test_active_owner_not_interrupted_by_recovery(tmp_path: Path) -> None:
    orch1 = Orchestrator(tmp_path)
    spec = SimulationRunSpec(name="active-owner", adapter_name="synthetic")
    run = orch1.create_run(spec)
    orch1.validate_run(run.run_id)
    tok = orch1.acquire_run_lease(run.run_id)
    orch1.store.transition_run(run.run_id, RunStatus.PREPARING, fencing_token=tok.fencing_token)
    orch1.store.transition_run(run.run_id, RunStatus.RUNNING, fencing_token=tok.fencing_token)

    # Second orchestrator starts up with auto_recover=True while orch1 holds active lease
    orch2 = Orchestrator(tmp_path, auto_recover=True)
    assert orch2.get_run(run.run_id).status == RunStatus.RUNNING
    orch1.release_run_lease(tok)
