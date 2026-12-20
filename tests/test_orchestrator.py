"""Tests for orchestration lifecycle, retries, timeouts, cancellation, recovery, and concurrency."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import pytest

from ueso import (
    Orchestrator,
    ParameterEntry,
    RetryPolicy,
    RunStatus,
    SimulationOutput,
    SimulationRunSpec,
    TimeoutPolicy,
)
from ueso.errors import ConcurrencyError, ValidationError

if TYPE_CHECKING:
    from pathlib import Path


def _make_spec(
    *,
    name: str = "test-sim",
    adapter_name: str = "synthetic",
    params: tuple[ParameterEntry, ...] = (),
    retry_policy: RetryPolicy | None = None,
    timeout_policy: TimeoutPolicy | None = None,
    expected_outputs: tuple[SimulationOutput, ...] = (),
) -> SimulationRunSpec:
    return SimulationRunSpec(
        name=name,
        adapter_name=adapter_name,
        parameters=params,
        retry_policy=retry_policy or RetryPolicy(),
        timeout_policy=timeout_policy or TimeoutPolicy(),
        expected_outputs=expected_outputs,
    )


def test_deterministic_synthetic_success_and_event_ordering(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path)
    spec = _make_spec(
        params=(ParameterEntry("mode", "success"), ParameterEntry("output_value", 99.5)),
        expected_outputs=(
            SimulationOutput(
                name="result",
                artifact_type="synthetic-json-result",
                relative_path="synthetic_result.json",
                required=True,
            ),
        ),
    )
    run = orch.create_run(spec)
    assert run.status == RunStatus.CREATED
    assert run.synthetic is True

    run = orch.validate_run(run.run_id)
    assert run.status == RunStatus.READY

    run = orch.start_run(run.run_id)
    assert run.status == RunStatus.SUCCEEDED
    assert run.current_attempt == 1

    events = orch.get_run_events(run.run_id)
    seqs = [e.sequence_number for e in events]
    assert seqs == list(range(1, len(events) + 1))
    assert [e.to_status for e in events] == [
        RunStatus.CREATED,
        RunStatus.VALIDATING,
        RunStatus.READY,
        RunStatus.PREPARING,
        RunStatus.RUNNING,
        RunStatus.COLLECTING,
        RunStatus.SUCCEEDED,
    ]

    artifacts = orch.get_artifacts(run.run_id)
    assert len(artifacts) == 2
    assert all(a.synthetic for a in artifacts)
    assert all(len(a.sha256) == 64 for a in artifacts)

    provenance = orch.get_provenance(run.run_id)
    assert len(provenance) == 1
    assert provenance[0].terminal_status == RunStatus.SUCCEEDED
    assert provenance[0].synthetic is True


def test_synthetic_failure(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path)
    spec = _make_spec(params=(ParameterEntry("mode", "fail"),))
    run = orch.create_run(spec)
    orch.validate_run(run.run_id)
    final = orch.start_run(run.run_id)
    assert final.status == RunStatus.FAILED
    assert final.last_error is not None
    assert final.last_error.code == "SYNTHETIC_FAILURE"
    assert final.last_error.retryable is False


def test_adapter_validation_failure_and_unsupported(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path)

    # Invalid synthetic mode -> FAILED during validate
    bad_spec = _make_spec(params=(ParameterEntry("mode", "nonexistent_mode"),))
    run1 = orch.create_run(bad_spec)
    validated1 = orch.validate_run(run1.run_id)
    assert validated1.status == RunStatus.FAILED

    # Unknown adapter -> UNSUPPORTED
    unknown_spec = _make_spec(adapter_name="no-such-solver")
    run2 = orch.create_run(unknown_spec)
    validated2 = orch.validate_run(run2.run_id)
    assert validated2.status == RunStatus.UNSUPPORTED

    # Unconfigured local-process adapter -> UNSUPPORTED
    local_spec = _make_spec(adapter_name="local-process")
    run3 = orch.create_run(local_spec)
    validated3 = orch.validate_run(run3.run_id)
    assert validated3.status == RunStatus.UNSUPPORTED


def test_cancellation_active_run_and_idempotency(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path, poll_interval_seconds=0.01)
    spec = _make_spec(
        params=(ParameterEntry("mode", "delay"), ParameterEntry("delay_seconds", 5.0)),
    )
    run = orch.create_run(spec)
    orch.validate_run(run.run_id)

    results: list[RunStatus] = []

    def _worker() -> None:
        res = orch.start_run(run.run_id)
        results.append(res.status)

    t = threading.Thread(target=_worker)
    t.start()

    # Wait briefly until RUNNING
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        cur = orch.get_run(run.run_id)
        if cur.status == RunStatus.RUNNING:
            break
        time.sleep(0.01)

    req1 = orch.cancel_run(run.run_id, reason="User abort")
    req2 = orch.cancel_run(run.run_id, reason="Duplicate abort")
    assert req1.run_id == run.run_id
    assert req2.run_id == run.run_id

    t.join(timeout=3.0)
    assert not t.is_alive()
    assert results == [RunStatus.CANCELLED]
    assert orch.get_run(run.run_id).status == RunStatus.CANCELLED


def test_timeout_monotonic(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path, poll_interval_seconds=0.01)
    spec = _make_spec(
        params=(ParameterEntry("mode", "timeout"),),
        timeout_policy=TimeoutPolicy(run_timeout_seconds=0.1),
    )
    run = orch.create_run(spec)
    orch.validate_run(run.run_id)
    final = orch.start_run(run.run_id)
    assert final.status == RunStatus.TIMED_OUT
    assert final.last_error is not None
    assert final.last_error.code == "EXECUTION_TIMEOUT"


def test_retry_eligibility_succeeds_on_second_attempt(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path)
    spec = _make_spec(
        params=(
            ParameterEntry("mode", "transient_fail_then_succeed"),
            ParameterEntry("fail_until_attempt", 2),
        ),
        retry_policy=RetryPolicy(
            max_attempts=3,
            initial_delay_seconds=0.01,
            max_delay_seconds=0.05,
        ),
    )
    run = orch.create_run(spec)
    orch.validate_run(run.run_id)
    final = orch.start_run(run.run_id)
    assert final.status == RunStatus.SUCCEEDED
    assert final.current_attempt == 2
    attempts = orch.get_attempts(run.run_id)
    assert len(attempts) == 2
    assert attempts[0].status == RunStatus.FAILED
    assert attempts[1].status == RunStatus.SUCCEEDED


def test_retry_exhaustion(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path)
    spec = _make_spec(
        params=(ParameterEntry("mode", "always_transient_fail"),),
        retry_policy=RetryPolicy(
            max_attempts=2,
            initial_delay_seconds=0.01,
            max_delay_seconds=0.02,
        ),
    )
    run = orch.create_run(spec)
    orch.validate_run(run.run_id)
    final = orch.start_run(run.run_id)
    assert final.status == RunStatus.FAILED
    assert final.current_attempt == 2

    with pytest.raises(ValidationError, match="exhausted max_attempts"):
        orch.retry_run(run.run_id)


def test_duplicate_start_prevention_concurrent(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path, poll_interval_seconds=0.01)
    spec = _make_spec(
        params=(ParameterEntry("mode", "delay"), ParameterEntry("delay_seconds", 0.15)),
    )
    run = orch.create_run(spec)
    orch.validate_run(run.run_id)

    outcomes: list[str] = []

    def _try_start() -> None:
        try:
            res = orch.start_run(run.run_id)
            outcomes.append(f"ok:{res.status.value}")
        except ConcurrencyError:
            outcomes.append("rejected")

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(_try_start) for _ in range(4)]
        for f in futures:
            f.result()

    assert outcomes.count("ok:SUCCEEDED") == 1
    assert outcomes.count("rejected") == 3


def test_persistence_across_restart_and_crash_recovery(tmp_path: Path) -> None:
    orch1 = Orchestrator(tmp_path)
    spec = _make_spec(
        params=(ParameterEntry("mode", "success"),),
        retry_policy=RetryPolicy(max_attempts=2),
    )
    run_done = orch1.create_run(spec)
    orch1.validate_run(run_done.run_id)
    orch1.start_run(run_done.run_id)

    # Simulate crash mid-RUNNING for a second run
    run_crashed = orch1.create_run(spec)
    orch1.validate_run(run_crashed.run_id)
    orch1.store.acquire_execution_ownership(run_crashed.run_id, "dead_owner:1")
    orch1.store.create_attempt(run_crashed.run_id, 1, "dead_owner:1", synthetic=True)
    orch1.store.transition_run(
        run_crashed.run_id,
        RunStatus.PREPARING,
        attempt_number=1,
    )
    orch1.store.transition_run(
        run_crashed.run_id,
        RunStatus.RUNNING,
        attempt_number=1,
    )
    orch1.store.update_attempt(run_crashed.run_id, 1, status=RunStatus.RUNNING)

    # New Orchestrator instance simulates process restart
    orch2 = Orchestrator(tmp_path, auto_recover=True)

    persisted_done = orch2.get_run(run_done.run_id)
    assert persisted_done.status == RunStatus.SUCCEEDED
    assert len(orch2.get_artifacts(run_done.run_id)) == 2

    recovered = orch2.get_run(run_crashed.run_id)
    assert recovered.status == RunStatus.INTERRUPTED
    assert recovered.owner_token is None
    attempts = orch2.get_attempts(run_crashed.run_id)
    assert attempts[0].status == RunStatus.INTERRUPTED

    # Original events preserved + recovery transition appended
    events = orch2.get_run_events(run_crashed.run_id)
    assert events[-1].to_status == RunStatus.INTERRUPTED
    assert events[-1].actor == "recovery"
    assert [e.sequence_number for e in events] == list(range(1, len(events) + 1))

    # Explicit retry after recovery succeeds
    retried = orch2.retry_run(run_crashed.run_id)
    assert retried.status == RunStatus.SUCCEEDED
    assert retried.current_attempt == 2
