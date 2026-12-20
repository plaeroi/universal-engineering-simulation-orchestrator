"""Stable public Python SDK for UESO v0.2.0."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ueso.orchestrator import Orchestrator

if TYPE_CHECKING:
    from ueso.contracts import (
        ArtifactManifest,
        CancellationRequest,
        HeartbeatRecord,
        LeasePolicy,
        LeaseToken,
        ProvenanceRecord,
        RecoveryDecision,
        RunAttempt,
        RunEvent,
        RunLease,
        RunStatus,
        SimulationRun,
        SimulationRunSpec,
        SolverAdapterDescriptor,
        WorkerIdentity,
        WorkerSession,
    )
    from ueso.plugins.contracts import (
        ExecutionAuthorization,
        PluginCapability,
        PluginHealthStatus,
        PluginRecord,
    )


class UESOClient:
    """High-level public SDK facade wrapping Orchestrator."""

    def __init__(self, base_dir: Path | str = ".ueso") -> None:
        self._orchestrator = Orchestrator(Path(base_dir))

    @property
    def orchestrator(self) -> Orchestrator:
        return self._orchestrator

    def list_adapters(self) -> list[SolverAdapterDescriptor]:
        return self._orchestrator.list_adapters()

    def create_run(
        self,
        spec: SimulationRunSpec,
        *,
        run_id: str | None = None,
    ) -> SimulationRun:
        return self._orchestrator.create_run(spec, run_id=run_id)

    def validate_run(self, run_id: str) -> SimulationRun:
        return self._orchestrator.validate_run(run_id)

    def start_run(
        self,
        run_id: str,
        *,
        idempotency_key: str | None = None,
    ) -> SimulationRun:
        return self._orchestrator.start_run(run_id, idempotency_key=idempotency_key)

    def get_run(self, run_id: str) -> SimulationRun:
        return self._orchestrator.get_run(run_id)

    def list_runs(
        self,
        *,
        status: RunStatus | None = None,
        limit: int = 100,
    ) -> list[SimulationRun]:
        return self._orchestrator.list_runs(status=status, limit=limit)

    def cancel_run(
        self,
        run_id: str,
        *,
        requested_by: str = "user",
        reason: str = "Cancellation requested",
        idempotency_key: str | None = None,
    ) -> CancellationRequest:
        return self._orchestrator.cancel_run(
            run_id,
            requested_by=requested_by,
            reason=reason,
            idempotency_key=idempotency_key,
        )

    def retry_run(
        self,
        run_id: str,
        *,
        idempotency_key: str | None = None,
    ) -> SimulationRun:
        return self._orchestrator.retry_run(run_id, idempotency_key=idempotency_key)

    def get_run_events(self, run_id: str) -> list[RunEvent]:
        return self._orchestrator.get_run_events(run_id)

    def get_artifacts(self, run_id: str) -> list[ArtifactManifest]:
        return self._orchestrator.get_artifacts(run_id)

    def get_attempts(self, run_id: str) -> list[RunAttempt]:
        return self._orchestrator.get_attempts(run_id)

    def get_provenance(self, run_id: str) -> list[ProvenanceRecord]:
        return self._orchestrator.get_provenance(run_id)

    # v0.2.0 Cross-Process Ownership & Recovery SDK methods
    def register_worker(self, identity: WorkerIdentity | None = None) -> WorkerSession:
        return self._orchestrator.register_worker(identity)

    def list_worker_sessions(self, *, active_only: bool = False) -> list[WorkerSession]:
        return self._orchestrator.list_worker_sessions(active_only=active_only)

    def acquire_run_lease(
        self,
        run_id: str,
        worker_session_id: str | None = None,
        *,
        lease_policy: LeasePolicy | None = None,
    ) -> LeaseToken:
        return self._orchestrator.acquire_run_lease(
            run_id, worker_session_id, lease_policy=lease_policy
        )

    def renew_run_lease(
        self,
        token: LeaseToken,
        *,
        lease_policy: LeasePolicy | None = None,
    ) -> HeartbeatRecord:
        return self._orchestrator.renew_run_lease(token, lease_policy=lease_policy)

    def release_run_lease(self, token: LeaseToken) -> None:
        self._orchestrator.release_run_lease(token)

    def get_run_ownership(self, run_id: str) -> RunLease | None:
        return self._orchestrator.get_run_ownership(run_id)

    def reconcile_run(self, run_id: str, *, resolve_ambiguous: bool = False) -> RecoveryDecision:
        return self._orchestrator.reconcile_run(run_id, resolve_ambiguous=resolve_ambiguous)

    def get_recovery_evidence(self, run_id: str) -> list[RecoveryDecision]:
        return self._orchestrator.get_recovery_evidence(run_id)

    # v0.3.0 Plugin & Solver SDK methods
    def discover_plugins(self, plugin_dir: Path | str) -> list[PluginRecord]:
        return self._orchestrator.discover_plugins(Path(plugin_dir))

    def list_plugins(self) -> list[PluginRecord]:
        return self._orchestrator.list_plugins()

    def inspect_plugin(self, plugin_id: str) -> PluginRecord:
        return self._orchestrator.inspect_plugin(plugin_id)

    def get_plugin_capabilities(self, plugin_id: str) -> tuple[PluginCapability, ...]:
        return self._orchestrator.plugins.get_capabilities(plugin_id)

    def authorize_plugin(self, authorization: ExecutionAuthorization) -> PluginRecord:
        return self._orchestrator.authorize_plugin(authorization)

    def disable_plugin(self, plugin_id: str) -> PluginRecord:
        return self._orchestrator.disable_plugin(plugin_id)

    def plugin_health(self, plugin_id: str) -> PluginHealthStatus:
        return self._orchestrator.plugin_health(plugin_id)

    def list_solvers(self) -> list[PluginRecord]:
        return self._orchestrator.list_solvers()


def create_run(
    spec: SimulationRunSpec,
    *,
    base_dir: Path | str = ".ueso",
    run_id: str | None = None,
) -> SimulationRun:
    return UESOClient(base_dir).create_run(spec, run_id=run_id)


def validate_run(run_id: str, *, base_dir: Path | str = ".ueso") -> SimulationRun:
    return UESOClient(base_dir).validate_run(run_id)


def start_run(
    run_id: str,
    *,
    base_dir: Path | str = ".ueso",
    idempotency_key: str | None = None,
) -> SimulationRun:
    return UESOClient(base_dir).start_run(run_id, idempotency_key=idempotency_key)


def get_run(run_id: str, *, base_dir: Path | str = ".ueso") -> SimulationRun:
    return UESOClient(base_dir).get_run(run_id)


def list_runs(
    *,
    base_dir: Path | str = ".ueso",
    status: RunStatus | None = None,
    limit: int = 100,
) -> list[SimulationRun]:
    return UESOClient(base_dir).list_runs(status=status, limit=limit)


def cancel_run(
    run_id: str,
    *,
    base_dir: Path | str = ".ueso",
    requested_by: str = "user",
    reason: str = "Cancellation requested",
    idempotency_key: str | None = None,
) -> CancellationRequest:
    return UESOClient(base_dir).cancel_run(
        run_id,
        requested_by=requested_by,
        reason=reason,
        idempotency_key=idempotency_key,
    )


def retry_run(
    run_id: str,
    *,
    base_dir: Path | str = ".ueso",
    idempotency_key: str | None = None,
) -> SimulationRun:
    return UESOClient(base_dir).retry_run(run_id, idempotency_key=idempotency_key)


def get_run_events(run_id: str, *, base_dir: Path | str = ".ueso") -> list[RunEvent]:
    return UESOClient(base_dir).get_run_events(run_id)


def get_artifacts(run_id: str, *, base_dir: Path | str = ".ueso") -> list[ArtifactManifest]:
    return UESOClient(base_dir).get_artifacts(run_id)


def register_worker(
    identity: WorkerIdentity | None = None,
    *,
    base_dir: Path | str = ".ueso",
) -> WorkerSession:
    return UESOClient(base_dir).register_worker(identity)


def acquire_run_lease(
    run_id: str,
    worker_session_id: str | None = None,
    *,
    base_dir: Path | str = ".ueso",
    lease_policy: LeasePolicy | None = None,
) -> LeaseToken:
    return UESOClient(base_dir).acquire_run_lease(
        run_id, worker_session_id, lease_policy=lease_policy
    )


def renew_run_lease(
    token: LeaseToken,
    *,
    base_dir: Path | str = ".ueso",
    lease_policy: LeasePolicy | None = None,
) -> HeartbeatRecord:
    return UESOClient(base_dir).renew_run_lease(token, lease_policy=lease_policy)


def release_run_lease(token: LeaseToken, *, base_dir: Path | str = ".ueso") -> None:
    UESOClient(base_dir).release_run_lease(token)


def get_run_ownership(run_id: str, *, base_dir: Path | str = ".ueso") -> RunLease | None:
    return UESOClient(base_dir).get_run_ownership(run_id)


def reconcile_run(
    run_id: str,
    *,
    base_dir: Path | str = ".ueso",
    resolve_ambiguous: bool = False,
) -> RecoveryDecision:
    return UESOClient(base_dir).reconcile_run(run_id, resolve_ambiguous=resolve_ambiguous)


def list_worker_sessions(
    *,
    base_dir: Path | str = ".ueso",
    active_only: bool = False,
) -> list[WorkerSession]:
    return UESOClient(base_dir).list_worker_sessions(active_only=active_only)


def get_recovery_evidence(
    run_id: str,
    *,
    base_dir: Path | str = ".ueso",
) -> list[RecoveryDecision]:
    return UESOClient(base_dir).get_recovery_evidence(run_id)


def discover_plugins(
    plugin_dir: Path | str,
    *,
    base_dir: Path | str = ".ueso",
) -> list[PluginRecord]:
    return UESOClient(base_dir).discover_plugins(plugin_dir)


def list_plugins(*, base_dir: Path | str = ".ueso") -> list[PluginRecord]:
    return UESOClient(base_dir).list_plugins()


def inspect_plugin(plugin_id: str, *, base_dir: Path | str = ".ueso") -> PluginRecord:
    return UESOClient(base_dir).inspect_plugin(plugin_id)


def get_plugin_capabilities(
    plugin_id: str, *, base_dir: Path | str = ".ueso"
) -> tuple[PluginCapability, ...]:
    return UESOClient(base_dir).get_plugin_capabilities(plugin_id)


def list_solvers(*, base_dir: Path | str = ".ueso") -> list[PluginRecord]:
    return UESOClient(base_dir).list_solvers()
