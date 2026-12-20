"""Versioned cross-project integration contracts for UESO v0.3.1."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING

from ueso.contracts import (
    CONTRACT_SCHEMA_VERSION,
    ArtifactManifest,
    RunResources,
    RunStatus,
    utc_now_iso,
)

if TYPE_CHECKING:
    from ueso.security import JsonValue

WORKFLOW_CONTRACT_ID = "ueso.interop.workflow"
DISPATCHER_CONTRACT_ID = "ueso.interop.dispatcher"
ARTIFACT_BRIDGE_CONTRACT_ID = "ueso.interop.artifact_bridge"
EVVE_CONTRACT_ID = "ueso.interop.evve"
INTEGRATION_CONTRACT_VERSION = "1.0.0"


class IntegrationAvailability(StrEnum):
    """Availability and verification classification for upstream integrations."""

    LIVE_AVAILABLE = "LIVE_AVAILABLE"
    UNAVAILABLE = "UNAVAILABLE"
    INCOMPATIBLE = "INCOMPATIBLE"


@dataclass(frozen=True, slots=True)
class WorkflowSubmissionRequest:
    """Inbound workflow task request mapped from Engineering Workflow Engine."""

    workflow_id: str
    task_id: str
    plugin_id: str
    spec_name: str
    parameters: tuple[tuple[str, str | int | float | bool], ...] = ()
    idempotency_key: str | None = None
    contract_id: str = WORKFLOW_CONTRACT_ID
    contract_version: str = INTEGRATION_CONTRACT_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "contract_id": self.contract_id,
            "contract_version": self.contract_version,
            "workflow_id": self.workflow_id,
            "task_id": self.task_id,
            "plugin_id": self.plugin_id,
            "spec_name": self.spec_name,
            "parameters": [[k, v] for k, v in self.parameters],
            "idempotency_key": self.idempotency_key,
        }


@dataclass(frozen=True, slots=True)
class WorkflowSubmissionReceipt:
    """Receipt returned to Engineering Workflow Engine after UESO run submission."""

    workflow_id: str
    task_id: str
    run_id: str
    status: RunStatus
    artifact_ids: tuple[str, ...]
    live_ewe_detected: bool
    ewe_plan_id: str | None = None
    ewe_state: str | None = None
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "workflow_id": self.workflow_id,
            "task_id": self.task_id,
            "run_id": self.run_id,
            "status": self.status.value,
            "artifact_ids": list(self.artifact_ids),
            "live_ewe_detected": self.live_ewe_detected,
            "ewe_plan_id": self.ewe_plan_id,
            "ewe_state": self.ewe_state,
        }


@dataclass(frozen=True, slots=True)
class ComputePlacementOutcome:
    """Validated compute placement decision from Intelligent Compute Dispatcher."""

    run_id: str
    worker_id: str
    accepted: bool
    cpu_cores: int
    memory_mb: int
    reason: str
    live_icd_used: bool
    assignment_id: str | None = None
    contract_id: str = DISPATCHER_CONTRACT_ID
    contract_version: str = INTEGRATION_CONTRACT_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "contract_id": self.contract_id,
            "contract_version": self.contract_version,
            "run_id": self.run_id,
            "worker_id": self.worker_id,
            "accepted": self.accepted,
            "cpu_cores": self.cpu_cores,
            "memory_mb": self.memory_mb,
            "reason": self.reason,
            "live_icd_used": self.live_icd_used,
            "assignment_id": self.assignment_id,
        }


@dataclass(frozen=True, slots=True)
class ArtifactExchangeReceipt:
    """Result of exchanging a UESO ArtifactManifest through UEAB."""

    run_id: str
    attempt_number: int
    artifact_id: str
    relative_path: str
    sha256: str
    ueab_validated: bool
    live_ueab_used: bool
    diagnostics: str
    exchanged_at: str = field(default_factory=utc_now_iso)
    contract_id: str = ARTIFACT_BRIDGE_CONTRACT_ID
    contract_version: str = INTEGRATION_CONTRACT_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "contract_id": self.contract_id,
            "contract_version": self.contract_version,
            "run_id": self.run_id,
            "attempt_number": self.attempt_number,
            "artifact_id": self.artifact_id,
            "relative_path": self.relative_path,
            "sha256": self.sha256,
            "ueab_validated": self.ueab_validated,
            "live_ueab_used": self.live_ueab_used,
            "diagnostics": self.diagnostics,
            "exchanged_at": self.exchanged_at,
        }


@dataclass(frozen=True, slots=True)
class EVVEVerificationOutcome:
    """Scientific verification outcome returned by EVVE (distinct from RunStatus.SUCCEEDED)."""

    run_id: str
    attempt_number: int
    orchestration_status: RunStatus
    evve_verdict: str
    evve_version: str
    live_evve_used: bool
    evidence_digest: str
    summary: str
    verified_at: str = field(default_factory=utc_now_iso)
    contract_id: str = EVVE_CONTRACT_ID
    contract_version: str = INTEGRATION_CONTRACT_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "contract_id": self.contract_id,
            "contract_version": self.contract_version,
            "run_id": self.run_id,
            "attempt_number": self.attempt_number,
            "orchestration_status": self.orchestration_status.value,
            "evve_verdict": self.evve_verdict,
            "evve_version": self.evve_version,
            "live_evve_used": self.live_evve_used,
            "evidence_digest": self.evidence_digest,
            "summary": self.summary,
            "verified_at": self.verified_at,
        }


@dataclass(frozen=True, slots=True)
class IntegrationTraceEvent:
    """Structured monotonic trace event across ecosystem boundaries."""

    sequence_number: int
    stage: str
    component: str
    run_id: str
    attempt_number: int | None
    outcome: str
    duration_ms: float
    recorded_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "sequence_number": self.sequence_number,
            "stage": self.stage,
            "component": self.component,
            "run_id": self.run_id,
            "attempt_number": self.attempt_number,
            "outcome": self.outcome,
            "duration_ms": self.duration_ms,
            "recorded_at": self.recorded_at,
        }


@dataclass(frozen=True, slots=True)
class EndToEndWorkflowReport:
    """Complete audit report for an end-to-end UESO ecosystem workflow."""

    workflow_receipt: WorkflowSubmissionReceipt
    placement_outcome: ComputePlacementOutcome
    artifacts: tuple[ArtifactManifest, ...]
    artifact_exchange_receipts: tuple[ArtifactExchangeReceipt, ...]
    evve_outcome: EVVEVerificationOutcome
    provenance_count: int
    all_identifiers_consistent: bool
    real_components: tuple[str, ...]
    mocked_components: tuple[str, ...]
    stage_latencies_ms: tuple[tuple[str, float], ...] = ()
    trace_events: tuple[IntegrationTraceEvent, ...] = ()
    reservation_id: str | None = None
    reservation_state: str | None = None
    scientific_accepted: bool = True
    workflow_accepted: bool = True

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "workflow_receipt": self.workflow_receipt.to_dict(),
            "placement_outcome": self.placement_outcome.to_dict(),
            "artifacts": [a.to_dict() for a in self.artifacts],
            "artifact_exchange_receipts": [r.to_dict() for r in self.artifact_exchange_receipts],
            "evve_outcome": self.evve_outcome.to_dict(),
            "provenance_count": self.provenance_count,
            "all_identifiers_consistent": self.all_identifiers_consistent,
            "real_components": list(self.real_components),
            "mocked_components": list(self.mocked_components),
            "stage_latencies_ms": [[k, v] for k, v in self.stage_latencies_ms],
            "trace_events": [t.to_dict() for t in self.trace_events],
            "reservation_id": self.reservation_id,
            "reservation_state": self.reservation_state,
            "scientific_accepted": self.scientific_accepted,
            "workflow_accepted": self.workflow_accepted,
        }


def compute_placement_resources_valid(resources: RunResources) -> bool:
    """Validate resource envelope bounds before compute placement."""
    return resources.cpu_cores >= 1 and resources.memory_mb >= 1 and resources.scratch_mb >= 1
