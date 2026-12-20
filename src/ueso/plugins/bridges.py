"""Built-in reference plugins, deterministic mock solver, and external solver bridges."""

from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ueso.adapters.base import CollectedArtifactSpec, PollResult, RunContext, RunHandle
from ueso.adapters.local_process import MAX_CAPTURED_OUTPUT_BYTES, RestrictedLocalProcessAdapter
from ueso.adapters.synthetic import DeterministicSyntheticAdapter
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
from ueso.plugins.contracts import (
    ADAPTER_API_VERSION,
    PLUGIN_MANIFEST_SCHEMA_VERSION,
    PluginCapability,
    PluginManifest,
    PluginTrustLevel,
)
from ueso.process_probe import capture_process_create_time

if TYPE_CHECKING:
    from pathlib import Path

    from ueso.plugins.registry import PluginRegistry

BUILTIN_SYNTHETIC_MANIFEST = PluginManifest(
    plugin_id="org.ueso.synthetic",
    name="UESO Deterministic Synthetic Solver",
    plugin_version="0.3.0",
    manifest_schema_version=PLUGIN_MANIFEST_SCHEMA_VERSION,
    adapter_api_version=ADAPTER_API_VERSION,
    description=(
        "Built-in deterministic synthetic adapter for lifecycle, retry, timeout, "
        "cancellation, and artifact verification without external solvers."
    ),
    provider="UESO Core",
    supported_os=("windows", "linux", "darwin"),
    supported_domains=("synthetic", "verification"),
    supported_execution_modes=("in-process-synthetic",),
    required_capabilities=(
        PluginCapability.SOLVER_VALIDATE,
        PluginCapability.SOLVER_PREPARE,
        PluginCapability.SOLVER_EXECUTE,
        PluginCapability.SOLVER_CANCEL,
        PluginCapability.SOLVER_COLLECT,
        PluginCapability.SOLVER_HEALTH,
        PluginCapability.ARTIFACT_WRITE,
        PluginCapability.PROVENANCE_EMIT,
    ),
    artifact_formats=("json", "text"),
    trust_level=PluginTrustLevel.BUILTIN,
    capability_limitations=("Produces synthetic test fixtures only; not a physics solver.",),
)

BUILTIN_LOCAL_PROCESS_MANIFEST = PluginManifest(
    plugin_id="org.ueso.local-process",
    name="UESO Restricted Local Process Adapter",
    plugin_version="0.3.0",
    manifest_schema_version=PLUGIN_MANIFEST_SCHEMA_VERSION,
    adapter_api_version=ADAPTER_API_VERSION,
    description=(
        "Restricted local process adapter requiring explicit administrator allowlists, "
        "fixed arguments, and secret-free environments."
    ),
    provider="UESO Core",
    supported_os=("windows", "linux", "darwin"),
    supported_domains=("generic-process",),
    supported_execution_modes=("restricted-subprocess",),
    required_capabilities=(
        PluginCapability.SOLVER_VALIDATE,
        PluginCapability.SOLVER_PREPARE,
        PluginCapability.SOLVER_EXECUTE,
        PluginCapability.SOLVER_CANCEL,
        PluginCapability.SOLVER_COLLECT,
    ),
    artifact_formats=("log",),
    trust_level=PluginTrustLevel.TRUSTED_LOCAL,
    capability_limitations=("Disabled by default until administrator allowlist is configured.",),
)

BUILTIN_REFERENCE_MOCK_MANIFEST = PluginManifest(
    plugin_id="org.ueso.reference-mock",
    name="UESO Deterministic Reference Mock Solver",
    plugin_version="0.3.0",
    manifest_schema_version=PLUGIN_MANIFEST_SCHEMA_VERSION,
    adapter_api_version=ADAPTER_API_VERSION,
    description=(
        "Deterministic reference mock solver plugin for end-to-end plugin contract "
        "and artifact interoperability verification."
    ),
    provider="UESO Core",
    supported_os=("windows", "linux", "darwin"),
    supported_domains=("reference-fixture",),
    supported_execution_modes=("deterministic-mock",),
    required_capabilities=(
        PluginCapability.SOLVER_VALIDATE,
        PluginCapability.SOLVER_PREPARE,
        PluginCapability.SOLVER_EXECUTE,
        PluginCapability.SOLVER_CANCEL,
        PluginCapability.SOLVER_COLLECT,
        PluginCapability.SOLVER_HEALTH,
        PluginCapability.ARTIFACT_WRITE,
        PluginCapability.PROVENANCE_EMIT,
    ),
    artifact_formats=("json",),
    trust_level=PluginTrustLevel.BUILTIN,
    capability_limitations=("Test fixture only; never produces real engineering physics results.",),
)

BUILTIN_GENERIC_BRIDGE_MANIFEST = PluginManifest(
    plugin_id="org.ueso.generic-process",
    name="UESO Generic External Process Bridge",
    plugin_version="0.3.0",
    manifest_schema_version=PLUGIN_MANIFEST_SCHEMA_VERSION,
    adapter_api_version=ADAPTER_API_VERSION,
    description=(
        "Secure generic external solver bridge requiring explicit ExecutionAuthorization."
    ),
    provider="UESO Core",
    supported_os=("windows", "linux", "darwin"),
    supported_domains=("external-process",),
    supported_execution_modes=("authorized-subprocess",),
    required_capabilities=(
        PluginCapability.SOLVER_VALIDATE,
        PluginCapability.SOLVER_PREPARE,
        PluginCapability.SOLVER_EXECUTE,
        PluginCapability.SOLVER_CANCEL,
        PluginCapability.SOLVER_COLLECT,
    ),
    artifact_formats=("log", "json"),
    trust_level=PluginTrustLevel.UNTRUSTED_DISCOVERED,
    capability_limitations=("Default-deny until ExecutionAuthorization is registered.",),
)

BUILTIN_OPENFOAM_MANIFEST = PluginManifest(
    plugin_id="org.ueso.openfoam",
    name="UESO OpenFOAM Bridge Contract",
    plugin_version="0.3.0",
    manifest_schema_version=PLUGIN_MANIFEST_SCHEMA_VERSION,
    adapter_api_version=ADAPTER_API_VERSION,
    description=(
        "Narrowly scoped OpenFOAM solver bridge contract (validates case controlDict "
        "and requires explicit executable authorization)."
    ),
    provider="UESO Core",
    supported_os=("linux", "windows"),
    supported_domains=("cfd",),
    supported_execution_modes=("authorized-subprocess",),
    required_capabilities=(
        PluginCapability.SOLVER_VALIDATE,
        PluginCapability.SOLVER_PREPARE,
        PluginCapability.SOLVER_EXECUTE,
        PluginCapability.SOLVER_CANCEL,
        PluginCapability.SOLVER_COLLECT,
    ),
    artifact_formats=("log", "foam-case"),
    trust_level=PluginTrustLevel.UNTRUSTED_DISCOVERED,
    external_solver_name="OpenFOAM",
    external_solver_version_req=">=v2012",
    capability_limitations=("Optional external solver; OpenFOAM is not bundled with UESO.",),
)

BUILTIN_SU2_MANIFEST = PluginManifest(
    plugin_id="org.ueso.su2",
    name="UESO SU2 Bridge Contract",
    plugin_version="0.3.0",
    manifest_schema_version=PLUGIN_MANIFEST_SCHEMA_VERSION,
    adapter_api_version=ADAPTER_API_VERSION,
    description=(
        "Narrowly scoped SU2_CFD solver bridge contract (validates .cfg configuration "
        "and requires explicit executable authorization)."
    ),
    provider="UESO Core",
    supported_os=("linux", "windows", "darwin"),
    supported_domains=("cfd", "aerodynamics"),
    supported_execution_modes=("authorized-subprocess",),
    required_capabilities=(
        PluginCapability.SOLVER_VALIDATE,
        PluginCapability.SOLVER_PREPARE,
        PluginCapability.SOLVER_EXECUTE,
        PluginCapability.SOLVER_CANCEL,
        PluginCapability.SOLVER_COLLECT,
    ),
    artifact_formats=("log", "csv", "vtu"),
    trust_level=PluginTrustLevel.UNTRUSTED_DISCOVERED,
    external_solver_name="SU2",
    external_solver_version_req=">=7.0.0",
    capability_limitations=("Optional external solver; SU2 is not bundled with UESO.",),
)


@dataclass(slots=True)
class _MockSolverState:
    duration_seconds: float
    started_monotonic: float
    fail: bool
    attempt_number: int
    seed_value: float
    cancelled: bool = False


class DeterministicMockSolverAdapter:
    """Explicitly labeled deterministic mock solver plugin for integration testing."""

    NAME = "org.ueso.reference-mock"
    VERSION = "0.3.0"

    def describe(self) -> SolverAdapterDescriptor:
        return SolverAdapterDescriptor(
            name=self.NAME,
            version=self.VERSION,
            description="Deterministic mock solver test fixture (not a physics solver).",
            capabilities=(
                SolverCapability.SYNTHETIC,
                SolverCapability.CANCELLATION,
                SolverCapability.TIMEOUT,
                SolverCapability.DETERMINISTIC_ARTIFACTS,
            ),
            is_available=True,
            availability_reason="built-in deterministic mock solver fixture",
            synthetic=True,
        )

    def validate(self, run_spec: SimulationRunSpec) -> None:
        params = run_spec.parameter_map()
        delay = params.get("delay_seconds", 0.01)
        if (
            isinstance(delay, bool)
            or not isinstance(delay, (int, float))
            or delay < 0.0
            or delay > 30.0
        ):
            raise AdapterValidationError("delay_seconds must be in [0.0, 30.0]")

    def prepare(self, run_context: RunContext) -> None:
        run_context.workspace_dir.mkdir(parents=True, exist_ok=True)

    def launch(self, run_context: RunContext) -> RunHandle:
        params = run_context.spec.parameter_map()
        delay = float(params.get("delay_seconds", 0.01))
        fail = bool(params.get("inject_failure", False))
        seed = float(params.get("seed_value", 1.0))
        state = _MockSolverState(
            duration_seconds=delay,
            started_monotonic=time.monotonic(),
            fail=fail,
            attempt_number=run_context.attempt_number,
            seed_value=seed,
        )
        return RunHandle(
            run_id=run_context.run_id,
            attempt_number=run_context.attempt_number,
            adapter_name=self.NAME,
            internal_state=state,
        )

    def poll(self, run_handle: RunHandle) -> PollResult:
        state = run_handle.internal_state
        if not isinstance(state, _MockSolverState):
            raise AdapterValidationError("Invalid mock solver state")
        if state.cancelled or run_handle.cancelled:
            return PollResult(
                finished=True,
                exit_code=130,
                error=RunError(
                    code="CANCELLED",
                    message="Mock solver cancelled",
                    category=ErrorCategory.CANCELLATION,
                    retryable=False,
                    attempt_number=state.attempt_number,
                ),
            )
        if (time.monotonic() - state.started_monotonic) < state.duration_seconds:
            return PollResult(finished=False, progress_message="mock solver running")
        if state.fail:
            return PollResult(
                finished=True,
                exit_code=1,
                error=RunError(
                    code="MOCK_SOLVER_FAILURE",
                    message="Injected mock solver failure",
                    category=ErrorCategory.EXECUTION,
                    retryable=False,
                    attempt_number=state.attempt_number,
                ),
            )
        return PollResult(finished=True, exit_code=0, error=None)

    def cancel(self, run_handle: RunHandle) -> None:
        run_handle.cancelled = True
        if isinstance(run_handle.internal_state, _MockSolverState):
            run_handle.internal_state.cancelled = True

    def collect(self, run_context: RunContext) -> tuple[CollectedArtifactSpec, ...]:
        params = run_context.spec.parameter_map()
        seed = float(params.get("seed_value", 1.0))
        sig = hashlib.sha256(f"{run_context.spec.compute_digest()}:{seed}".encode()).hexdigest()[
            :16
        ]
        payload = {
            "synthetic": True,
            "fixture": "deterministic-mock-solver",
            "notice": "TEST FIXTURE ONLY - NOT REAL ENGINEERING PHYSICS OUTPUT",
            "run_id": run_context.run_id,
            "attempt_number": run_context.attempt_number,
            "signature": sig,
        }
        out_path = run_context.workspace_dir / "mock_solver_output.json"
        out_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return (
            CollectedArtifactSpec(
                relative_path="mock_solver_output.json",
                artifact_type="mock-solver-json",
            ),
        )

    def cleanup(self, run_context: RunContext) -> None:
        return None


@dataclass(slots=True)
class _BridgeProcessState:
    process: subprocess.Popen[bytes]
    stdout_path: Path
    stderr_path: Path
    attempt_number: int
    cancelled: bool = False


class GenericExternalProcessBridge:
    """Secure generic external solver bridge backed by ExecutionAuthorization."""

    NAME = "org.ueso.generic-process"
    VERSION = "0.3.0"

    def __init__(
        self,
        *,
        executable: Path | None = None,
        args_template: tuple[str, ...] = (),
        allowed_env_vars: tuple[str, ...] = (),
        max_output_bytes: int = MAX_CAPTURED_OUTPUT_BYTES,
    ) -> None:
        self._executable = executable
        self._args_template = args_template
        self._allowed_env_vars = allowed_env_vars
        self._max_output_bytes = max_output_bytes

    def describe(self) -> SolverAdapterDescriptor:
        available = self._executable is not None and self._executable.exists()
        return SolverAdapterDescriptor(
            name=self.NAME,
            version=self.VERSION,
            description="Generic external process bridge requiring ExecutionAuthorization.",
            capabilities=(
                SolverCapability.LOCAL_PROCESS,
                SolverCapability.CANCELLATION,
                SolverCapability.TIMEOUT,
            ),
            is_available=available,
            availability_reason=(
                f"Configured executable: {self._executable}"
                if available
                else "No authorized external solver executable configured"
            ),
            synthetic=False,
        )

    def validate(self, run_spec: SimulationRunSpec) -> None:
        if self._executable is None or not self._executable.exists():
            raise UnsupportedAdapterError(f"{self.NAME} has no authorized executable configured")
        if not self._executable.is_absolute():
            raise AdapterValidationError("Bridge executable must be absolute")

    def prepare(self, run_context: RunContext) -> None:
        run_context.workspace_dir.mkdir(parents=True, exist_ok=True)

    def launch(self, run_context: RunContext) -> RunHandle:
        if self._executable is None:
            raise UnsupportedAdapterError(f"{self.NAME} executable not configured")
        clean_env: dict[str, str] = {}
        for var in self._allowed_env_vars:
            if var in os.environ:
                clean_env[var] = os.environ[var]

        stdout_path = run_context.workspace_dir / "stdout.log"
        stderr_path = run_context.workspace_dir / "stderr.log"
        creationflags = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if sys.platform == "win32" else 0
        )
        start_new_session = sys.platform != "win32"

        with stdout_path.open("wb") as out_f, stderr_path.open("wb") as err_f:
            proc = subprocess.Popen(  # noqa: S603
                [str(self._executable), *self._args_template],
                cwd=str(run_context.workspace_dir),
                env=clean_env,
                stdout=out_f,
                stderr=err_f,
                shell=False,
                creationflags=creationflags,
                start_new_session=start_new_session,
            )

        pgid: int | None = None
        if sys.platform != "win32":
            try:
                pgid = os.getpgid(proc.pid)
            except OSError:
                pgid = None

        proc_id = ProcessIdentity(
            pid=proc.pid,
            pgid=pgid,
            executable=str(self._executable),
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
            process_identity=proc_id,
            internal_state=_BridgeProcessState(
                process=proc,
                stdout_path=stdout_path,
                stderr_path=stderr_path,
                attempt_number=run_context.attempt_number,
            ),
        )

    def poll(self, run_handle: RunHandle) -> PollResult:
        state = run_handle.internal_state
        if not isinstance(state, _BridgeProcessState):
            raise RuntimeError("Invalid bridge RunHandle state")
        rc = state.process.poll()
        if rc is None:
            return PollResult(finished=False, progress_message="external solver running")
        if state.cancelled or run_handle.cancelled:
            return PollResult(
                finished=True,
                exit_code=rc,
                error=RunError(
                    code="CANCELLED",
                    message="External process cancelled",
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
                    code="PROCESS_EXIT_NONZERO",
                    message=f"External process exited with code {rc}",
                    category=ErrorCategory.EXECUTION,
                    retryable=False,
                    attempt_number=state.attempt_number,
                ),
            )
        return PollResult(finished=True, exit_code=0, error=None)

    def cancel(self, run_handle: RunHandle) -> None:
        run_handle.cancelled = True
        state = run_handle.internal_state
        if not isinstance(state, _BridgeProcessState):
            return
        state.cancelled = True
        if state.process.poll() is not None:
            return
        try:
            if sys.platform == "win32":
                state.process.terminate()
            else:
                os.killpg(state.process.pid, signal.SIGTERM)
        except OSError:
            pass

    def collect(self, run_context: RunContext) -> tuple[CollectedArtifactSpec, ...]:
        out: list[CollectedArtifactSpec] = []
        for fn, tp in (("stdout.log", "solver-stdout"), ("stderr.log", "solver-stderr")):
            p = run_context.workspace_dir / fn
            if p.exists() and p.is_file():
                out.append(CollectedArtifactSpec(relative_path=fn, artifact_type=tp))
        return tuple(out)

    def cleanup(self, run_context: RunContext) -> None:
        return None


class OpenFOAMBridge(GenericExternalProcessBridge):
    """Narrowly scoped OpenFOAM case bridge (requires authorized solver executable)."""

    NAME = "org.ueso.openfoam"
    VERSION = "0.3.0"

    def validate(self, run_spec: SimulationRunSpec) -> None:
        super().validate(run_spec)
        params = run_spec.parameter_map()
        case_dir = params.get("case_dir")
        if not isinstance(case_dir, str) or not case_dir.strip():
            raise AdapterValidationError("OpenFOAMBridge requires string parameter 'case_dir'")


class SU2Bridge(GenericExternalProcessBridge):
    """Narrowly scoped SU2_CFD bridge (requires authorized SU2 executable)."""

    NAME = "org.ueso.su2"
    VERSION = "0.3.0"

    def validate(self, run_spec: SimulationRunSpec) -> None:
        super().validate(run_spec)
        params = run_spec.parameter_map()
        cfg = params.get("config_file")
        if not isinstance(cfg, str) or not cfg.endswith(".cfg"):
            raise AdapterValidationError("SU2Bridge requires '.cfg' parameter 'config_file'")


def register_builtin_plugins(
    registry: PluginRegistry,
    *,
    synthetic_adapter: DeterministicSyntheticAdapter | None = None,
    local_process_adapter: RestrictedLocalProcessAdapter | None = None,
) -> None:
    """Register UESO's built-in reference plugins and optional solver bridge contracts."""
    registry.register_adapter(
        BUILTIN_SYNTHETIC_MANIFEST,
        synthetic_adapter or DeterministicSyntheticAdapter(),
        source="builtin",
        auto_authorize=True,
    )
    registry.register_adapter(
        BUILTIN_REFERENCE_MOCK_MANIFEST,
        DeterministicMockSolverAdapter(),
        source="builtin",
        auto_authorize=True,
    )
    registry.register_adapter(
        BUILTIN_LOCAL_PROCESS_MANIFEST,
        local_process_adapter or RestrictedLocalProcessAdapter(),
        source="builtin",
        auto_authorize=False,
    )
    registry.register_adapter(
        BUILTIN_GENERIC_BRIDGE_MANIFEST,
        GenericExternalProcessBridge(),
        source="builtin",
        auto_authorize=False,
    )
    registry.register_adapter(
        BUILTIN_OPENFOAM_MANIFEST,
        OpenFOAMBridge(),
        source="builtin",
        auto_authorize=False,
    )
    registry.register_adapter(
        BUILTIN_SU2_MANIFEST,
        SU2Bridge(),
        source="builtin",
        auto_authorize=False,
    )
