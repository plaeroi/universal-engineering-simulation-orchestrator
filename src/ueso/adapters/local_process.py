"""Restricted local process adapter with strict administrator allowlist."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ueso.adapters.base import CollectedArtifactSpec, PollResult, RunContext, RunHandle
from ueso.contracts import (
    ErrorCategory,
    ProcessIdentity,
    RunError,
    SimulationRunSpec,
    SolverAdapterDescriptor,
    SolverCapability,
    utc_now_iso,
)
from ueso.errors import AdapterValidationError, UnsupportedAdapterError
from ueso.process_probe import capture_process_create_time
from ueso.security import validate_identifier

if TYPE_CHECKING:
    from pathlib import Path

MAX_CAPTURED_OUTPUT_BYTES = 262_144  # 256 KiB per stream


@dataclass(frozen=True, slots=True)
class AllowedCommandTemplate:
    """Administrator-configured allowlisted executable template."""

    template_id: str
    executable: Path
    fixed_args: tuple[str, ...] = ()
    allowed_env_vars: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        validate_identifier(self.template_id, field_name="template_id")
        if not self.executable.is_absolute():
            raise ValueError("AllowedCommandTemplate.executable must be an absolute path")
        for arg in self.fixed_args:
            if "\x00" in arg:
                raise ValueError("AllowedCommandTemplate.fixed_args must not contain null bytes")
        for env_name in self.allowed_env_vars:
            validate_identifier(env_name, field_name="allowed_env_vars[]")


@dataclass(slots=True)
class _ProcessState:
    process: subprocess.Popen[bytes]
    stdout_path: Path
    stderr_path: Path
    attempt_number: int
    cancelled: bool = False


class RestrictedLocalProcessAdapter:
    """Local process adapter enforcing strict executable allowlist and no shell.

    If no allowlist templates are configured by the administrator, the adapter
    reports itself unavailable and rejects execution as UNSUPPORTED.
    """

    NAME = "local-process"
    VERSION = "0.1.0"

    def __init__(
        self,
        *,
        allowed_templates: tuple[AllowedCommandTemplate, ...] = (),
        max_output_bytes: int = MAX_CAPTURED_OUTPUT_BYTES,
    ) -> None:
        self._templates: dict[str, AllowedCommandTemplate] = {
            tpl.template_id: tpl for tpl in allowed_templates
        }
        self._max_output_bytes = max_output_bytes

    def describe(self) -> SolverAdapterDescriptor:
        available = len(self._templates) > 0
        reason = (
            f"{len(self._templates)} allowlisted command template(s) configured"
            if available
            else "No administrator-configured executable allowlist templates"
        )
        return SolverAdapterDescriptor(
            name=self.NAME,
            version=self.VERSION,
            description=(
                "Restricted local process adapter requiring administrator-configured "
                "executable allowlists, fixed argument templates, and clean environments."
            ),
            capabilities=(
                SolverCapability.LOCAL_PROCESS,
                SolverCapability.CANCELLATION,
                SolverCapability.TIMEOUT,
            ),
            supported_os=("windows", "linux", "darwin"),
            is_available=available,
            availability_reason=reason,
            synthetic=False,
        )

    def validate(self, run_spec: SimulationRunSpec) -> None:
        if not self._templates:
            raise UnsupportedAdapterError(
                "Restricted local-process adapter has no administrator-configured allowlist"
            )
        params = run_spec.parameter_map()
        template_id = params.get("command_template_id")
        if not isinstance(template_id, str) or template_id not in self._templates:
            raise AdapterValidationError(f"Unknown or missing command_template_id {template_id!r}")
        tpl = self._templates[template_id]
        if not tpl.executable.exists() or not tpl.executable.is_file():
            raise AdapterValidationError(f"Allowlisted executable does not exist: {tpl.executable}")

    def prepare(self, run_context: RunContext) -> None:
        run_context.workspace_dir.mkdir(parents=True, exist_ok=True)

    def launch(self, run_context: RunContext) -> RunHandle:
        if not self._templates:
            raise UnsupportedAdapterError("No allowlisted command templates configured")
        params = run_context.spec.parameter_map()
        template_id = str(params["command_template_id"])
        tpl = self._templates[template_id]

        # Build minimal, secret-free environment from explicit allowlist only.
        clean_env: dict[str, str] = {}
        for var in tpl.allowed_env_vars:
            if var in os.environ:
                clean_env[var] = os.environ[var]

        stdout_path = run_context.workspace_dir / "stdout.log"
        stderr_path = run_context.workspace_dir / "stderr.log"

        creationflags = 0
        start_new_session = False
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            start_new_session = True

        with stdout_path.open("wb") as out_f, stderr_path.open("wb") as err_f:
            proc = subprocess.Popen(  # noqa: S603
                [str(tpl.executable), *tpl.fixed_args],
                cwd=str(run_context.workspace_dir),
                env=clean_env,
                stdout=out_f,
                stderr=err_f,
                shell=False,
                creationflags=creationflags,
                start_new_session=start_new_session,
            )

        state = _ProcessState(
            process=proc,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
            attempt_number=run_context.attempt_number,
        )
        pgid: int | None = None
        if sys.platform != "win32":
            try:
                pgid = os.getpgid(proc.pid)
            except OSError:
                pgid = None
        proc_identity = ProcessIdentity(
            pid=proc.pid,
            pgid=pgid,
            executable=str(tpl.executable),
            launch_timestamp=utc_now_iso(),
            worker_session_id=run_context.worker_session_id or "local",
            attempt_id=run_context.attempt_id or f"att_{run_context.attempt_number}",
            process_create_time=capture_process_create_time(proc.pid),
        )
        return RunHandle(
            run_id=run_context.run_id,
            attempt_number=run_context.attempt_number,
            adapter_name=self.NAME,
            worker_pid=proc.pid,
            process_identity=proc_identity,
            internal_state=state,
        )

    def poll(self, run_handle: RunHandle) -> PollResult:
        state = run_handle.internal_state
        if not isinstance(state, _ProcessState):
            raise RuntimeError("Invalid local-process RunHandle state")

        rc = state.process.poll()
        if rc is None:
            return PollResult(finished=False, progress_message="process running")

        self._truncate_log(state.stdout_path)
        self._truncate_log(state.stderr_path)

        if state.cancelled or run_handle.cancelled:
            return PollResult(
                finished=True,
                exit_code=rc,
                error=RunError(
                    code="CANCELLED",
                    message="Local process cancelled",
                    category=ErrorCategory.CANCELLATION,
                    retryable=False,
                    attempt_number=state.attempt_number,
                ),
            )

        if rc != 0:
            return PollResult(
                finished=True,
                exit_code=rc,
                error=RunError(
                    code="PROCESS_NONZERO_EXIT",
                    message=f"Process exited with code {rc}",
                    category=ErrorCategory.EXECUTION,
                    retryable=False,
                    attempt_number=state.attempt_number,
                ),
            )

        return PollResult(finished=True, exit_code=0, error=None)

    def cancel(self, run_handle: RunHandle) -> None:
        run_handle.cancelled = True
        state = run_handle.internal_state
        if not isinstance(state, _ProcessState):
            return
        state.cancelled = True
        proc = state.process
        if proc.poll() is not None:
            return
        try:
            if sys.platform == "win32":
                proc.terminate()
            else:
                os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except OSError:
                pass

    def collect(self, run_context: RunContext) -> tuple[CollectedArtifactSpec, ...]:
        artifacts: list[CollectedArtifactSpec] = []
        for filename, art_type in (
            ("stdout.log", "process-stdout"),
            ("stderr.log", "process-stderr"),
        ):
            path = run_context.workspace_dir / filename
            if path.exists() and path.is_file():
                self._truncate_log(path)
                artifacts.append(
                    CollectedArtifactSpec(relative_path=filename, artifact_type=art_type)
                )
        ws_resolved = run_context.workspace_dir.resolve()
        collected_rel = {a.relative_path for a in artifacts}
        for expected in run_context.spec.expected_outputs:
            if expected.relative_path in collected_rel:
                continue
            candidate = (ws_resolved / expected.relative_path).resolve()
            if candidate.is_relative_to(ws_resolved) and candidate.exists() and candidate.is_file():
                artifacts.append(
                    CollectedArtifactSpec(
                        relative_path=expected.relative_path,
                        artifact_type=expected.artifact_type,
                    )
                )
                collected_rel.add(expected.relative_path)
        return tuple(artifacts)

    def cleanup(self, run_context: RunContext) -> None:
        return None

    def _truncate_log(self, path: Path) -> None:
        if not path.exists() or not path.is_file():
            return
        size = path.stat().st_size
        if size <= self._max_output_bytes:
            return
        with path.open("rb") as handle:
            data = handle.read(self._max_output_bytes)
        marker = b"\n[UESO: output truncated at size limit]\n"
        path.write_bytes(data + marker)
