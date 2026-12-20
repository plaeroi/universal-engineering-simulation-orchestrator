"""Stable solver adapter protocol and execution context contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    import threading
    from pathlib import Path

    from ueso.contracts import ProcessIdentity, RunError, SimulationRunSpec, SolverAdapterDescriptor


@dataclass(frozen=True, slots=True)
class RunContext:
    """Execution context passed to adapter lifecycle methods."""

    run_id: str
    attempt_number: int
    spec: SimulationRunSpec
    workspace_dir: Path
    cancel_event: threading.Event
    synthetic: bool = False
    attempt_id: str = ""
    worker_session_id: str = ""


@dataclass(slots=True)
class RunHandle:
    """Opaque handle representing an active adapter execution."""

    run_id: str
    attempt_number: int
    adapter_name: str
    worker_pid: int | None = None
    cancelled: bool = False
    process_identity: ProcessIdentity | None = None
    internal_state: object = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class PollResult:
    """Result of polling an active adapter execution."""

    finished: bool
    exit_code: int | None = None
    error: RunError | None = None
    progress_message: str = ""


@dataclass(frozen=True, slots=True)
class CollectedArtifactSpec:
    """Artifact declaration returned by adapter.collect()."""

    relative_path: str
    artifact_type: str


@runtime_checkable
class SolverAdapter(Protocol):
    """Protocol that all UESO solver adapters must implement."""

    def describe(self) -> SolverAdapterDescriptor:
        """Return adapter metadata, version, capabilities, and availability."""
        ...

    def validate(self, run_spec: SimulationRunSpec) -> None:
        """Validate run_spec against adapter contracts. Raise AdapterValidationError if invalid."""
        ...

    def prepare(self, run_context: RunContext) -> None:
        """Prepare workspace and inputs before launching."""
        ...

    def launch(self, run_context: RunContext) -> RunHandle:
        """Start simulation execution and return a RunHandle."""
        ...

    def poll(self, run_handle: RunHandle) -> PollResult:
        """Poll execution status without blocking indefinitely."""
        ...

    def cancel(self, run_handle: RunHandle) -> None:
        """Request cancellation of the active execution."""
        ...

    def collect(self, run_context: RunContext) -> tuple[CollectedArtifactSpec, ...]:
        """Return relative paths and types of artifacts produced in workspace_dir."""
        ...

    def cleanup(self, run_context: RunContext) -> None:
        """Perform best-effort post-run cleanup."""
        ...
