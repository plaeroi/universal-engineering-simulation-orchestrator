"""Optional ecosystem interoperability contracts (Workflow, Dispatcher, Artifact Bridge, EVVE).

These are versioned, zero-dependency boundary contracts for mock and future live integration.
They do not execute external services or claim live integration without testing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from ueso.contracts import (
    CONTRACT_SCHEMA_VERSION,
    ArtifactManifest,
    RunResources,
    RunStatus,
    utc_now_iso,
)

if TYPE_CHECKING:
    from ueso.security import JsonValue


@dataclass(frozen=True, slots=True)
class WorkflowEngineRequest:
    """Inbound simulation request contract from Engineering Workflow Engine."""

    workflow_id: str
    step_id: str
    plugin_id: str
    spec_digest: str
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "workflow_id": self.workflow_id,
            "step_id": self.step_id,
            "plugin_id": self.plugin_id,
            "spec_digest": self.spec_digest,
        }


@dataclass(frozen=True, slots=True)
class WorkflowEngineResponse:
    """Outbound status/artifact reference returned to Engineering Workflow Engine."""

    workflow_id: str
    step_id: str
    run_id: str
    status: RunStatus
    artifact_ids: tuple[str, ...]
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "workflow_id": self.workflow_id,
            "step_id": self.step_id,
            "run_id": self.run_id,
            "status": self.status.value,
            "artifact_ids": list(self.artifact_ids),
        }


@dataclass(frozen=True, slots=True)
class ComputePlacementRequest:
    """Placement request contract for Intelligent Compute Dispatcher."""

    run_id: str
    plugin_id: str
    resources: RunResources
    required_os: tuple[str, ...]
    schema_version: str = CONTRACT_SCHEMA_VERSION


@dataclass(frozen=True, slots=True)
class ComputePlacementDecision:
    """Placement decision returned by Intelligent Compute Dispatcher."""

    run_id: str
    target_worker_id: str
    accepted: bool
    reason: str
    schema_version: str = CONTRACT_SCHEMA_VERSION


@dataclass(frozen=True, slots=True)
class ArtifactBridgeEnvelope:
    """Versioned metadata exchange envelope for Universal Engineering Artifact Bridge."""

    run_id: str
    attempt_number: int
    plugin_id: str
    artifacts: tuple[ArtifactManifest, ...]
    exported_at: str = field(default_factory=utc_now_iso)
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "attempt_number": self.attempt_number,
            "plugin_id": self.plugin_id,
            "artifacts": [a.to_dict() for a in self.artifacts],
            "exported_at": self.exported_at,
        }


@dataclass(frozen=True, slots=True)
class EVVEVerificationRequest:
    """Verification handoff contract for Engineering Verification & Validation Engine (EVVE)."""

    run_id: str
    attempt_number: int
    plugin_id: str
    orchestration_status: RunStatus
    artifact_ids: tuple[str, ...]
    schema_version: str = CONTRACT_SCHEMA_VERSION


@dataclass(frozen=True, slots=True)
class EVVEVerificationReport:
    """Verification outcome returned by EVVE (distinct from UESO RunStatus.SUCCEEDED)."""

    run_id: str
    verdict: str  # e.g., PASS / FAIL / INCONCLUSIVE (decided by EVVE, never UESO)
    summary: str
    verified_at: str = field(default_factory=utc_now_iso)
    schema_version: str = CONTRACT_SCHEMA_VERSION


@runtime_checkable
class EVVEBridgeProtocol(Protocol):
    """Optional protocol for forwarding completed run artifacts to EVVE."""

    def submit_for_verification(
        self, request: EVVEVerificationRequest
    ) -> EVVEVerificationReport: ...


@runtime_checkable
class ComputeDispatcherProtocol(Protocol):
    """Optional protocol for Intelligent Compute Dispatcher placement."""

    def request_placement(self, request: ComputePlacementRequest) -> ComputePlacementDecision: ...
