"""Deterministic synthetic solver adapter for controlled testing and simulation."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ueso.adapters.base import CollectedArtifactSpec, PollResult, RunContext, RunHandle
from ueso.contracts import (
    ErrorCategory,
    RunError,
    SimulationRunSpec,
    SolverAdapterDescriptor,
    SolverCapability,
)
from ueso.errors import AdapterError, AdapterValidationError

if TYPE_CHECKING:
    import threading

_ALLOWED_MODES = frozenset(
    {
        "success",
        "fail",
        "transient_fail_then_succeed",
        "always_transient_fail",
        "delay",
        "timeout",
        "invalid_path_traversal",
    }
)


@dataclass(slots=True)
class _SyntheticState:
    mode: str
    duration_seconds: float
    started_monotonic: float
    attempt_number: int
    fail_until_attempt: int
    failure_code: str
    cancel_event: threading.Event
    output_value: float
    finished: bool = False
    cancelled: bool = False


class DeterministicSyntheticAdapter:
    """Safe, deterministic synthetic adapter that never invokes external solvers.

    All outputs are explicitly labeled as synthetic.
    """

    NAME = "synthetic"
    VERSION = "0.1.0"

    def describe(self) -> SolverAdapterDescriptor:
        return SolverAdapterDescriptor(
            name=self.NAME,
            version=self.VERSION,
            description=(
                "Deterministic synthetic adapter for lifecycle, retry, timeout, "
                "cancellation, and artifact verification without external solvers."
            ),
            capabilities=(
                SolverCapability.SYNTHETIC,
                SolverCapability.CANCELLATION,
                SolverCapability.TIMEOUT,
                SolverCapability.DETERMINISTIC_ARTIFACTS,
                SolverCapability.RETRY_TRANSIENT,
                SolverCapability.PROGRESS_POLLING,
            ),
            supported_os=("windows", "linux", "darwin"),
            is_available=True,
            availability_reason="built-in synthetic adapter",
            synthetic=True,
        )

    def validate(self, run_spec: SimulationRunSpec) -> None:
        params = run_spec.parameter_map()
        mode = params.get("mode", "success")
        if not isinstance(mode, str) or mode not in _ALLOWED_MODES:
            raise AdapterValidationError(
                f"Unsupported synthetic mode {mode!r}; allowed: {sorted(_ALLOWED_MODES)}"
            )

        delay = params.get("delay_seconds", 0.02)
        if (
            isinstance(delay, bool)
            or not isinstance(delay, (int, float))
            or delay < 0.0
            or delay > 60.0
        ):
            raise AdapterValidationError(
                "synthetic parameter 'delay_seconds' must be a number in [0.0, 60.0]"
            )

        fail_until = params.get("fail_until_attempt", 2)
        if (
            isinstance(fail_until, bool)
            or not isinstance(fail_until, int)
            or fail_until < 1
            or fail_until > 10
        ):
            raise AdapterValidationError(
                "synthetic parameter 'fail_until_attempt' must be an integer in [1, 10]"
            )

        output_val = params.get("output_value", 42.0)
        if isinstance(output_val, bool) or not isinstance(output_val, (int, float)):
            raise AdapterValidationError("synthetic parameter 'output_value' must be numeric")

    def prepare(self, run_context: RunContext) -> None:
        run_context.workspace_dir.mkdir(parents=True, exist_ok=True)
        params = run_context.spec.parameter_map()
        if params.get("fail_in_prepare") is True:
            raise AdapterError(
                "Simulated failure during prepare phase",
                code="SYNTHETIC_PREPARE_FAILURE",
                retryable=False,
                category=ErrorCategory.EXECUTION.value,
            )

    def launch(self, run_context: RunContext) -> RunHandle:
        params = run_context.spec.parameter_map()
        mode = str(params.get("mode", "success"))
        delay = float(params.get("delay_seconds", 0.02))
        if mode == "timeout":
            delay = max(delay, run_context.spec.timeout_policy.run_timeout_seconds + 5.0)
        fail_until = int(params.get("fail_until_attempt", 2))
        failure_code = str(params.get("failure_code", "SYNTHETIC_FAILURE"))
        output_value = float(params.get("output_value", 42.0))

        state = _SyntheticState(
            mode=mode,
            duration_seconds=delay,
            started_monotonic=time.monotonic(),
            attempt_number=run_context.attempt_number,
            fail_until_attempt=fail_until,
            failure_code=failure_code,
            cancel_event=run_context.cancel_event,
            output_value=output_value,
        )
        return RunHandle(
            run_id=run_context.run_id,
            attempt_number=run_context.attempt_number,
            adapter_name=self.NAME,
            worker_pid=None,
            internal_state=state,
        )

    def poll(self, run_handle: RunHandle) -> PollResult:
        state = run_handle.internal_state
        if not isinstance(state, _SyntheticState):
            raise AdapterError("Invalid synthetic RunHandle state", code="INTERNAL_HANDLE_ERROR")

        if state.cancelled or run_handle.cancelled or state.cancel_event.is_set():
            state.cancelled = True
            state.finished = True
            return PollResult(
                finished=True,
                exit_code=130,
                error=RunError(
                    code="CANCELLED",
                    message="Synthetic execution cancelled",
                    category=ErrorCategory.CANCELLATION,
                    retryable=False,
                    attempt_number=state.attempt_number,
                ),
                progress_message="cancelled",
            )

        elapsed = time.monotonic() - state.started_monotonic
        if elapsed < state.duration_seconds:
            return PollResult(
                finished=False,
                progress_message=(
                    f"synthetic running ({elapsed:.3f}s/{state.duration_seconds:.3f}s)"
                ),
            )

        state.finished = True

        if state.mode == "fail":
            return PollResult(
                finished=True,
                exit_code=1,
                error=RunError(
                    code=state.failure_code,
                    message="Deliberate synthetic failure",
                    category=ErrorCategory.EXECUTION,
                    retryable=False,
                    attempt_number=state.attempt_number,
                ),
                progress_message="failed",
            )

        if state.mode == "always_transient_fail":
            return PollResult(
                finished=True,
                exit_code=2,
                error=RunError(
                    code="TRANSIENT_FAILURE",
                    message="Simulated transient infrastructure failure",
                    category=ErrorCategory.TRANSIENT_INFRASTRUCTURE,
                    retryable=True,
                    attempt_number=state.attempt_number,
                ),
                progress_message="transient_failure",
            )

        if (
            state.mode == "transient_fail_then_succeed"
            and state.attempt_number < state.fail_until_attempt
        ):
            return PollResult(
                finished=True,
                exit_code=2,
                error=RunError(
                    code="TRANSIENT_FAILURE",
                    message=(
                        f"Simulated transient failure on attempt {state.attempt_number} "
                        f"(succeeds at attempt {state.fail_until_attempt})"
                    ),
                    category=ErrorCategory.TRANSIENT_INFRASTRUCTURE,
                    retryable=True,
                    attempt_number=state.attempt_number,
                ),
                progress_message="transient_failure",
            )

        return PollResult(
            finished=True,
            exit_code=0,
            error=None,
            progress_message="completed",
        )

    def cancel(self, run_handle: RunHandle) -> None:
        run_handle.cancelled = True
        state = run_handle.internal_state
        if isinstance(state, _SyntheticState):
            state.cancelled = True
            state.cancel_event.set()

    def collect(self, run_context: RunContext) -> tuple[CollectedArtifactSpec, ...]:
        params = run_context.spec.parameter_map()
        mode = str(params.get("mode", "success"))
        if mode == "invalid_path_traversal":
            return (
                CollectedArtifactSpec(
                    relative_path="../escape.txt",
                    artifact_type="synthetic-result",
                ),
            )

        output_value = float(params.get("output_value", 42.0))
        digest_seed = f"{run_context.spec.compute_digest()}:{output_value}".encode()
        deterministic_checksum = hashlib.sha256(digest_seed).hexdigest()[:16]

        result_payload = {
            "synthetic": True,
            "notice": "SYNTHETIC OUTPUT - NOT A REAL SCIENTIFIC SOLVER RESULT",
            "adapter": self.NAME,
            "adapter_version": self.VERSION,
            "run_id": run_context.run_id,
            "attempt_number": run_context.attempt_number,
            "spec_name": run_context.spec.name,
            "spec_digest": run_context.spec.compute_digest(),
            "output_value": output_value,
            "deterministic_signature": deterministic_checksum,
        }

        result_path = run_context.workspace_dir / "synthetic_result.json"
        result_path.write_text(
            json.dumps(result_payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        summary_path = run_context.workspace_dir / "synthetic_summary.txt"
        summary_path.write_text(
            f"SYNTHETIC=true\n"
            f"RUN_ID={run_context.run_id}\n"
            f"ATTEMPT={run_context.attempt_number}\n"
            f"SIGNATURE={deterministic_checksum}\n",
            encoding="utf-8",
        )

        return (
            CollectedArtifactSpec(
                relative_path="synthetic_result.json",
                artifact_type="synthetic-json-result",
            ),
            CollectedArtifactSpec(
                relative_path="synthetic_summary.txt",
                artifact_type="synthetic-text-summary",
            ),
        )

    def cleanup(self, run_context: RunContext) -> None:
        # Synthetic adapter leaves deterministic artifacts in workspace_dir for audit.
        return None
