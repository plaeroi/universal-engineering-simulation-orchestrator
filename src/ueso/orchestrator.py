"""Core UESO v0.2.0 orchestration engine: fenced execution, leases, heartbeats, recovery."""

from __future__ import annotations

import contextlib
import hashlib
import os
import socket
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ueso.adapters.base import RunContext, RunHandle, SolverAdapter
from ueso.adapters.local_process import RestrictedLocalProcessAdapter
from ueso.adapters.registry import AdapterRegistry
from ueso.adapters.synthetic import DeterministicSyntheticAdapter
from ueso.artifacts import DEFAULT_MAX_ARTIFACT_BYTES, collect_artifact
from ueso.contracts import (
    ArtifactManifest,
    CancellationRequest,
    ErrorCategory,
    FencingToken,
    HeartbeatRecord,
    LeasePolicy,
    LeaseToken,
    OwnershipStatus,
    ProvenanceRecord,
    RecoveryClassification,
    RecoveryDecision,
    RecoveryEvidence,
    ReservationState,
    RunAttempt,
    RunError,
    RunEvent,
    RunLease,
    RunStatus,
    SimulationRun,
    SimulationRunSpec,
    SolverAdapterDescriptor,
    WorkerCapability,
    WorkerIdentity,
    WorkerSession,
    utc_now_iso,
)
from ueso.errors import (
    AdapterError,
    AdapterValidationError,
    ArtifactError,
    ExecutionTimeoutError,
    LeaseExpiredError,
    OwnershipConflictError,
    PluginIncompatibleError,
    PluginNotFoundError,
    PluginUnauthorizedError,
    RecoveryAmbiguousError,
    SecurityError,
    StaleFencingTokenError,
    UESOError,
    UnsupportedAdapterError,
    ValidationError,
)
from ueso.heartbeat import HeartbeatSupervisor
from ueso.lifecycle import ACTIVE_STATUSES, RETRYABLE_TERMINAL_STATUSES
from ueso.persistence import RunStore
from ueso.plugins.bridges import (
    DeterministicMockSolverAdapter,
    GenericExternalProcessBridge,
    OpenFOAMBridge,
    SU2Bridge,
    register_builtin_plugins,
)
from ueso.plugins.registry import PluginRegistry
from ueso.process_probe import probe_process_identity
from ueso.provenance import build_provenance_record
from ueso.security import validate_identifier

if TYPE_CHECKING:
    from ueso.plugins.contracts import (
        ExecutionAuthorization,
        PluginHealthStatus,
        PluginRecord,
    )

UESO_VERSION = "0.3.7"

_LEGACY_TO_PLUGIN_ID: dict[str, str] = {
    "synthetic": "org.ueso.synthetic",
    "local-process": "org.ueso.local-process",
}


@dataclass(slots=True)
class _ActiveExecution:
    run_id: str
    owner_token: str
    lease_token: LeaseToken
    cancel_event: threading.Event
    ownership_lost_event: threading.Event
    handle: RunHandle | None = None
    adapter: SolverAdapter | None = None


class Orchestrator:
    """Cross-process-safe simulation orchestrator backed by SQLite leases and fencing."""

    def __init__(
        self,
        base_dir: Path,
        *,
        registry: AdapterRegistry | None = None,
        plugin_registry: PluginRegistry | None = None,
        poll_interval_seconds: float = 0.01,
        max_artifact_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES,
        auto_recover: bool = True,
        lease_policy: LeasePolicy | None = None,
        worker_id: str | None = None,
    ) -> None:
        self.base_dir = base_dir.resolve()
        self.workspaces_dir = self.base_dir / "workspaces"
        self.workspaces_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.base_dir / "ueso.db"
        self.store = RunStore(self.db_path)
        self.registry = registry if registry is not None else AdapterRegistry()
        if registry is None:
            self.registry.register(DeterministicMockSolverAdapter())
            self.registry.register(GenericExternalProcessBridge())
            self.registry.register(OpenFOAMBridge())
            self.registry.register(SU2Bridge())
        self.plugins = plugin_registry if plugin_registry is not None else PluginRegistry()
        if plugin_registry is None:
            syn: DeterministicSyntheticAdapter | None = None
            loc: RestrictedLocalProcessAdapter | None = None
            with contextlib.suppress(UnsupportedAdapterError):
                a_syn = self.registry.get("synthetic")
                if isinstance(a_syn, DeterministicSyntheticAdapter):
                    syn = a_syn
            with contextlib.suppress(UnsupportedAdapterError):
                a_loc = self.registry.get("local-process")
                if isinstance(a_loc, RestrictedLocalProcessAdapter):
                    loc = a_loc
            register_builtin_plugins(
                self.plugins,
                synthetic_adapter=syn,
                local_process_adapter=loc,
            )
        self.poll_interval_seconds = poll_interval_seconds
        self.max_artifact_bytes = max_artifact_bytes
        self.lease_policy = lease_policy or LeasePolicy()
        self._worker_id = worker_id or f"worker_{uuid.uuid4().hex[:12]}"
        self._worker_identity = WorkerIdentity(
            worker_id=self._worker_id,
            pid=os.getpid(),
            started_at=utc_now_iso(),
            hostname=socket.gethostname() or "localhost",
            capabilities=(
                WorkerCapability.SYNTHETIC_EXECUTION,
                WorkerCapability.LOCAL_PROCESS_EXECUTION,
                WorkerCapability.HEARTBEAT_RENEWAL,
                WorkerCapability.CRASH_RECOVERY,
            ),
        )
        self._worker_session: WorkerSession | None = None
        self._active_lock = threading.RLock()
        self._active: dict[str, _ActiveExecution] = {}

        if auto_recover:
            self.recover_interrupted_runs()

    def ensure_worker_session(self) -> WorkerSession:
        """Return or register an active WorkerSession for this orchestrator instance."""
        with self._active_lock:
            if self._worker_session is None:
                self._worker_session = self.store.register_worker(self._worker_identity)
            return self._worker_session

    def register_worker(self, identity: WorkerIdentity | None = None) -> WorkerSession:
        ident = identity or self._worker_identity
        session = self.store.register_worker(ident)
        if identity is None:
            self._worker_session = session
        return session

    def list_worker_sessions(self, *, active_only: bool = False) -> list[WorkerSession]:
        return self.store.list_worker_sessions(active_only=active_only)

    def acquire_run_lease(
        self,
        run_id: str,
        worker_session_id: str | None = None,
        *,
        lease_policy: LeasePolicy | None = None,
    ) -> LeaseToken:
        sess_id = worker_session_id or self.ensure_worker_session().session_id
        return self.store.acquire_run_lease(
            run_id,
            sess_id,
            lease_policy=lease_policy or self.lease_policy,
        )

    def renew_run_lease(
        self,
        token: LeaseToken,
        *,
        lease_policy: LeasePolicy | None = None,
    ) -> HeartbeatRecord:
        return self.store.renew_run_lease(
            token,
            lease_policy=lease_policy or self.lease_policy,
        )

    def release_run_lease(self, token: LeaseToken) -> None:
        self.store.release_run_lease(token)

    def get_run_ownership(self, run_id: str) -> RunLease | None:
        return self.store.get_run_lease(run_id)

    def get_recovery_evidence(self, run_id: str) -> list[RecoveryDecision]:
        return self.store.list_recovery_decisions(run_id)

    def recover_interrupted_runs(self) -> list[SimulationRun]:
        """Inspect persisted nonterminal runs using durable leases and OS process probes.

        - Never interrupts a run with an active, unexpired lease (ACTIVE_OWNER).
        - Marks ambiguous/alive expired-lease processes as MANUAL_RECONCILIATION_REQUIRED.
        - Marks missing/non-process interrupted runs as INTERRUPTED (safe_to_retry=True).
        - Idempotent across repeated calls.
        """
        recovered: list[SimulationRun] = []
        for run in self.store.list_nonterminal_runs():
            if run.status not in ACTIVE_STATUSES:
                continue

            lease = self.store.get_run_lease(run.run_id)
            if lease is not None and lease.status == OwnershipStatus.ACTIVE:
                expired = self.store.mark_lease_expired_if_past_ttl(lease.lease_id)
                if not expired:
                    # Active valid owner exists in another (or this) process; do NOT interrupt!
                    continue
                lease = self.store.get_run_lease(run.run_id)

            decision = self._reconcile_nonterminal_run(run, lease)
            if decision.classification in (
                RecoveryClassification.RECOVERABLE,
                RecoveryClassification.MANUAL_RECONCILIATION_REQUIRED,
            ):
                recovered.append(self.store.get_run(run.run_id))

        # A successor on a READY run cannot own a prior lease's assignment.
        # Keep pre-lease placements and potentially running processes protected.
        for res in self.store.list_reservations(unresolved_only=True):
            lease = self.store.get_run_lease(res.run_id)
            if (
                lease is not None
                and lease.status == OwnershipStatus.ACTIVE
                and not self.store.mark_lease_expired_if_past_ttl(lease.lease_id)
                and not (
                    0 < res.fencing_epoch < lease.fencing_epoch
                    and self.store.get_run(res.run_id).status == RunStatus.READY
                )
            ):
                continue
            if res.state == ReservationState.REQUESTED and res.assignment_id is None:
                self.store.transition_reservation(
                    res.reservation_id,
                    ReservationState.RELEASED,
                    owner_session_id=res.owner_session_id,
                    fencing_epoch=res.fencing_epoch,
                    release_outcome="CANCELLED_BEFORE_ADMISSION",
                    reconcile=True,
                )
            elif res.state in (
                ReservationState.REQUESTED,
                ReservationState.ADMITTED,
                ReservationState.RELEASE_PENDING,
            ):
                self.store.transition_reservation(
                    res.reservation_id,
                    ReservationState.RECONCILIATION_REQUIRED,
                    owner_session_id=res.owner_session_id,
                    fencing_epoch=res.fencing_epoch,
                    failure_classification="EXTERNAL_SCHEDULER_STATE_UNVERIFIED",
                    reconcile=True,
                )

        return recovered

    def reconcile_run(
        self,
        run_id: str,
        *,
        resolve_ambiguous: bool = False,
    ) -> RecoveryDecision:
        """Explicitly inspect and reconcile a run's ownership and process state."""
        run = self.store.get_run(run_id)
        lease = self.store.get_run_lease(run_id)

        if run.status in ACTIVE_STATUSES:
            if lease is not None and lease.status == OwnershipStatus.ACTIVE:
                expired = self.store.mark_lease_expired_if_past_ttl(lease.lease_id)
                if not expired:
                    ev = RecoveryEvidence(
                        run_id=run_id,
                        attempt_id=lease.attempt_id,
                        lease_status=lease.status,
                        worker_session_id=lease.worker_session_id,
                        fencing_epoch=lease.fencing_epoch,
                        process_identity=None,
                        classification=RecoveryClassification.ACTIVE_OWNER,
                        details="Run has an active unexpired lease",
                    )
                    return RecoveryDecision(
                        decision_id=f"rec_{uuid.uuid4().hex[:16]}",
                        run_id=run_id,
                        classification=RecoveryClassification.ACTIVE_OWNER,
                        action_taken="none",
                        safe_to_retry=False,
                        reason="Active lease still valid",
                        evidence=ev,
                    )
                lease = self.store.get_run_lease(run_id)
            return self._reconcile_nonterminal_run(run, lease)

        # Already terminal (e.g. INTERRUPTED with reconciliation_required)
        requires_review = self.store.get_run_reconciliation_required(run_id)
        if resolve_ambiguous and requires_review:
            proc_id = (
                self.store.get_attempt_process_identity(run_id, run.current_attempt)
                if run.current_attempt > 0
                else None
            )
            if proc_id is not None:
                cls_proc, detail = probe_process_identity(proc_id)
                if cls_proc == RecoveryClassification.PROCESS_ALIVE:
                    raise RecoveryAmbiguousError(
                        f"Cannot clear reconciliation for {run_id!r}: {detail}"
                    )
            self.store.clear_reconciliation_flag(run_id)
            ev = RecoveryEvidence(
                run_id=run_id,
                attempt_id=lease.attempt_id if lease else None,
                lease_status=lease.status if lease else OwnershipStatus.UNOWNED,
                worker_session_id=lease.worker_session_id if lease else None,
                fencing_epoch=lease.fencing_epoch if lease else 0,
                process_identity=proc_id,
                classification=RecoveryClassification.RECOVERABLE,
                details="Operator resolved ambiguous reconciliation after process verification",
            )
            decision = RecoveryDecision(
                decision_id=f"rec_{uuid.uuid4().hex[:16]}",
                run_id=run_id,
                classification=RecoveryClassification.RECOVERABLE,
                action_taken="cleared_reconciliation_required",
                safe_to_retry=True,
                reason="Reconciliation resolved",
                evidence=ev,
            )
            self.store.save_recovery_decision(decision)
            return decision

        existing = self.store.list_recovery_decisions(run_id)
        # A crash can persist the run flag before the decision journal is updated.
        if requires_review and (
            not existing
            or existing[-1].classification != RecoveryClassification.MANUAL_RECONCILIATION_REQUIRED
            or existing[-1].safe_to_retry
        ):
            classification = RecoveryClassification.MANUAL_RECONCILIATION_REQUIRED
            reason = "Run requires manual reconciliation. Recovery journal is incomplete."
            return RecoveryDecision(
                decision_id=f"rec_{uuid.uuid4().hex[:16]}",
                run_id=run_id,
                classification=classification,
                action_taken="none",
                safe_to_retry=False,
                reason=reason,
                evidence=RecoveryEvidence(
                    run_id=run_id,
                    attempt_id=lease.attempt_id if lease else None,
                    lease_status=lease.status if lease else OwnershipStatus.UNOWNED,
                    worker_session_id=lease.worker_session_id if lease else None,
                    fencing_epoch=lease.fencing_epoch if lease else 0,
                    process_identity=self.store.get_attempt_process_identity(
                        run_id, run.current_attempt
                    )
                    if run.current_attempt
                    else None,
                    classification=classification,
                    details=reason,
                ),
            )
        if existing:
            return existing[-1]

        ev = RecoveryEvidence(
            run_id=run_id,
            attempt_id=lease.attempt_id if lease else None,
            lease_status=lease.status if lease else OwnershipStatus.UNOWNED,
            worker_session_id=lease.worker_session_id if lease else None,
            fencing_epoch=lease.fencing_epoch if lease else 0,
            process_identity=None,
            classification=RecoveryClassification.RECOVERABLE,
            details=f"Run is in terminal state {run.status.value}",
        )
        return RecoveryDecision(
            decision_id=f"rec_{uuid.uuid4().hex[:16]}",
            run_id=run_id,
            classification=RecoveryClassification.RECOVERABLE,
            action_taken="none",
            safe_to_retry=run.status in RETRYABLE_TERMINAL_STATUSES,
            reason=f"Run already in state {run.status.value}",
            evidence=ev,
        )

    def _reconcile_nonterminal_run(
        self, run: SimulationRun, lease: RunLease | None
    ) -> RecoveryDecision:
        if run.status == RunStatus.VALIDATING:
            err = RunError(
                code="VALIDATION_INTERRUPTED",
                message="Orchestrator restarted during validation",
                category=ErrorCategory.INTERNAL,
                retryable=False,
            )
            self.store.transition_run(
                run.run_id,
                RunStatus.FAILED,
                reason="Recovered interrupted validation on restart",
                actor="recovery",
                error=err,
                clear_owner=True,
            )
            ev = RecoveryEvidence(
                run_id=run.run_id,
                attempt_id=None,
                lease_status=lease.status if lease else OwnershipStatus.UNOWNED,
                worker_session_id=lease.worker_session_id if lease else None,
                fencing_epoch=lease.fencing_epoch if lease else 0,
                process_identity=None,
                classification=RecoveryClassification.RECOVERABLE,
                details="Interrupted during VALIDATING phase",
            )
            decision = RecoveryDecision(
                decision_id=f"rec_{uuid.uuid4().hex[:16]}",
                run_id=run.run_id,
                classification=RecoveryClassification.RECOVERABLE,
                action_taken="marked_failed_from_validating",
                safe_to_retry=False,
                reason="Validation interrupted prior to execution",
                evidence=ev,
            )
            self.store.save_recovery_decision(decision)
            return decision

        proc_id = (
            self.store.get_attempt_process_identity(run.run_id, run.current_attempt)
            if run.current_attempt > 0
            else None
        )
        proc_cls = RecoveryClassification.PROCESS_MISSING
        proc_detail = "No external OS process identity recorded"
        if proc_id is not None:
            proc_cls, proc_detail = probe_process_identity(proc_id)

        ambiguous_or_alive = proc_cls in (
            RecoveryClassification.PROCESS_ALIVE,
            RecoveryClassification.PROCESS_AMBIGUOUS,
        )
        classification = (
            RecoveryClassification.MANUAL_RECONCILIATION_REQUIRED
            if ambiguous_or_alive
            else RecoveryClassification.RECOVERABLE
        )
        err = RunError(
            code="MANUAL_RECONCILIATION_REQUIRED"
            if ambiguous_or_alive
            else "ORCHESTRATOR_INTERRUPTED",
            message=(
                f"Run interrupted in state {run.status.value}; {proc_detail}. "
                + (
                    "Automatic relaunch blocked until manual reconciliation."
                    if ambiguous_or_alive
                    else "Safe to retry explicitly."
                )
            ),
            category=ErrorCategory.INTERNAL,
            retryable=not ambiguous_or_alive,
            attempt_number=run.current_attempt if run.current_attempt > 0 else None,
        )

        if run.current_attempt > 0:
            self.store.update_attempt(
                run.run_id,
                run.current_attempt,
                status=RunStatus.INTERRUPTED,
                finished=True,
                error=err,
            )

        self.store.transition_run(
            run.run_id,
            RunStatus.INTERRUPTED,
            reason=err.message,
            actor="recovery",
            attempt_number=run.current_attempt if run.current_attempt > 0 else None,
            error=err,
            clear_owner=True,
            mark_reconciliation_required=ambiguous_or_alive,
        )

        ev = RecoveryEvidence(
            run_id=run.run_id,
            attempt_id=lease.attempt_id if lease else None,
            lease_status=lease.status if lease else OwnershipStatus.UNOWNED,
            worker_session_id=lease.worker_session_id if lease else None,
            fencing_epoch=lease.fencing_epoch if lease else 0,
            process_identity=proc_id,
            classification=classification,
            details=proc_detail,
        )
        decision = RecoveryDecision(
            decision_id=f"rec_{uuid.uuid4().hex[:16]}",
            run_id=run.run_id,
            classification=classification,
            action_taken=(
                "marked_interrupted_manual_reconciliation"
                if ambiguous_or_alive
                else "marked_interrupted_recoverable"
            ),
            safe_to_retry=not ambiguous_or_alive,
            reason=err.message,
            evidence=ev,
        )
        self.store.save_recovery_decision(decision)
        return decision

    def list_adapters(self) -> list[SolverAdapterDescriptor]:
        return self.registry.list_descriptors()

    def discover_plugins(self, plugin_dir: Path) -> list[PluginRecord]:
        records = self.plugins.discover_directory(plugin_dir)
        for rec in records:
            self.store.save_plugin_manifest(
                plugin_id=rec.manifest.plugin_id,
                plugin_version=rec.manifest.plugin_version,
                manifest_dict=rec.manifest.to_dict(),
                trust_level=rec.trust_level.value,
                registry_state=rec.state.value,
            )
        return records

    def list_plugins(self) -> list[PluginRecord]:
        return self.plugins.list_plugins()

    def inspect_plugin(self, plugin_id: str) -> PluginRecord:
        return self.plugins.inspect(plugin_id)

    def authorize_plugin(self, authorization: ExecutionAuthorization) -> PluginRecord:
        rec = self.plugins.authorize_execution(authorization)
        self.store.save_plugin_authorization(
            plugin_id=authorization.plugin_id,
            auth_dict=authorization.to_dict(),
        )
        return rec

    def disable_plugin(self, plugin_id: str) -> PluginRecord:
        return self.plugins.disable_plugin(plugin_id)

    def plugin_health(self, plugin_id: str) -> PluginHealthStatus:
        return self.plugins.health_check(plugin_id)

    def list_solvers(self) -> list[PluginRecord]:
        return [
            r
            for r in self.plugins.list_plugins()
            if r.manifest.external_solver_name
            or "synthetic" in r.manifest.supported_domains
            or "reference-fixture" in r.manifest.supported_domains
            or "external-process" in r.manifest.supported_domains
        ]

    def _resolve_adapter_for_run(self, adapter_name: str) -> SolverAdapter:
        plugin_id = _LEGACY_TO_PLUGIN_ID.get(adapter_name, adapter_name)
        try:
            rec = self.plugins.inspect(plugin_id)
        except PluginNotFoundError:
            return self.registry.get(adapter_name)

        if rec.state.value == "DISABLED":
            raise PluginUnauthorizedError(f"Plugin {plugin_id!r} is disabled")
        if not rec.compatible:
            raise PluginIncompatibleError(rec.compatibility_reason)

        try:
            return self.registry.get(adapter_name)
        except UnsupportedAdapterError:
            _, adapter, _ = self.plugins.resolve_for_execution(plugin_id)
            return adapter

    def create_run(
        self,
        spec: SimulationRunSpec,
        *,
        run_id: str | None = None,
    ) -> SimulationRun:
        resolved_id = run_id if run_id is not None else f"run_{uuid.uuid4().hex[:16]}"
        validate_identifier(resolved_id, field_name="run_id")

        workspace_dir = (self.workspaces_dir / resolved_id).resolve()
        if not workspace_dir.is_relative_to(self.workspaces_dir):
            raise SecurityError("Workspace path escapes workspaces root")
        workspace_dir.mkdir(parents=True, exist_ok=True)

        synthetic = False
        try:
            adapter = self._resolve_adapter_for_run(spec.adapter_name)
            synthetic = adapter.describe().synthetic
        except (UnsupportedAdapterError, PluginUnauthorizedError, PluginIncompatibleError):
            synthetic = False

        return self.store.create_run(
            resolved_id,
            spec,
            workspace_dir,
            synthetic=synthetic,
        )

    def validate_run(self, run_id: str) -> SimulationRun:
        run = self.store.get_run(run_id)
        if run.status != RunStatus.CREATED:
            raise ValidationError(
                f"Run {run_id!r} can only be validated from CREATED state "
                f"(current: {run.status.value})"
            )

        run = self.store.transition_run(
            run_id,
            RunStatus.VALIDATING,
            reason="Validating run specification against adapter contract",
        )

        try:
            adapter = self._resolve_adapter_for_run(run.spec.adapter_name)
            desc = adapter.describe()
            if not desc.is_available:
                raise UnsupportedAdapterError(
                    f"Adapter {desc.name!r} is unavailable: {desc.availability_reason}"
                )
            plugin_id = _LEGACY_TO_PLUGIN_ID.get(run.spec.adapter_name, run.spec.adapter_name)
            with contextlib.suppress(PluginNotFoundError):
                rec = self.plugins.inspect(plugin_id)
                self.store.bind_run_plugin(
                    run_id=run_id,
                    plugin_id=rec.manifest.plugin_id,
                    plugin_version=rec.manifest.plugin_version,
                )
            adapter.validate(run.spec)
        except UnsupportedAdapterError as exc:
            err = RunError(
                code=exc.code,
                message=str(exc),
                category=ErrorCategory.UNSUPPORTED,
                retryable=False,
            )
            return self.store.transition_run(
                run_id,
                RunStatus.UNSUPPORTED,
                reason=str(exc),
                error=err,
            )
        except (
            AdapterValidationError,
            ValidationError,
            SecurityError,
            PluginIncompatibleError,
            PluginUnauthorizedError,
        ) as exc:
            err = RunError(
                code=exc.code,
                message=str(exc),
                category=ErrorCategory.VALIDATION,
                retryable=False,
            )
            return self.store.transition_run(
                run_id,
                RunStatus.FAILED,
                reason=str(exc),
                error=err,
            )

        return self.store.transition_run(
            run_id,
            RunStatus.READY,
            reason="Specification validated and ready for execution",
        )

    def start_run(
        self,
        run_id: str,
        *,
        idempotency_key: str | None = None,
    ) -> SimulationRun:
        if idempotency_key is not None:
            digest = hashlib.sha256(f"start:{run_id}".encode()).hexdigest()
            cached = self.store.check_or_record_idempotency(
                idempotency_key, "start", run_id, digest
            )
            if cached is not None:
                return self.store.get_run(run_id)

        session = self.ensure_worker_session()
        lease_token = self.store.acquire_run_lease(
            run_id,
            session.session_id,
            lease_policy=self.lease_policy,
        )
        run = self.store.get_run(run_id)
        cancel_event = threading.Event()
        ownership_lost_event = threading.Event()
        if run.cancellation_requested:
            cancel_event.set()

        owner_str = f"{session.session_id}:{lease_token.fencing_epoch}"
        active = _ActiveExecution(
            run_id=run_id,
            owner_token=owner_str,
            lease_token=lease_token,
            cancel_event=cancel_event,
            ownership_lost_event=ownership_lost_event,
        )
        with self._active_lock:
            if run_id in self._active:
                self.store.release_run_lease(lease_token)
                raise OwnershipConflictError(f"Run {run_id!r} is already active in this process")
            self._active[run_id] = active

        hb = HeartbeatSupervisor(
            store=self.store,
            lease_token=lease_token,
            lease_policy=self.lease_policy,
            cancel_event=cancel_event,
            ownership_lost_event=ownership_lost_event,
        )
        hb.start()

        try:
            result = self._execute_with_retries(run, active)
            if idempotency_key is not None:
                digest = hashlib.sha256(f"start:{run_id}".encode()).hexdigest()
                self.store.check_or_record_idempotency(
                    idempotency_key, "start", run_id, digest, result.to_dict()
                )
            return result
        finally:
            hb.stop()
            with self._active_lock:
                self._active.pop(run_id, None)
            with contextlib.suppress(StaleFencingTokenError, LeaseExpiredError):
                self.store.release_run_lease(lease_token)

    def retry_run(
        self,
        run_id: str,
        *,
        idempotency_key: str | None = None,
    ) -> SimulationRun:
        if idempotency_key is not None:
            digest = hashlib.sha256(f"retry:{run_id}".encode()).hexdigest()
            cached = self.store.check_or_record_idempotency(
                idempotency_key, "retry", run_id, digest
            )
            if cached is not None:
                return self.store.get_run(run_id)

        self.store.prepare_retry_atomically(run_id)
        result = self.start_run(run_id)
        if idempotency_key is not None:
            digest = hashlib.sha256(f"retry:{run_id}".encode()).hexdigest()
            self.store.check_or_record_idempotency(
                idempotency_key, "retry", run_id, digest, result.to_dict()
            )
        return result

    def cancel_run(
        self,
        run_id: str,
        *,
        requested_by: str = "user",
        reason: str = "Cancellation requested",
        idempotency_key: str | None = None,
    ) -> CancellationRequest:
        if idempotency_key is not None:
            digest = hashlib.sha256(f"cancel:{run_id}:{reason}".encode()).hexdigest()
            cached = self.store.check_or_record_idempotency(
                idempotency_key, "cancel", run_id, digest
            )
            if cached is not None:
                return CancellationRequest(
                    run_id=str(cached["run_id"]),
                    requested_at=str(cached["requested_at"]),
                    requested_by=str(cached["requested_by"]),
                    reason=str(cached["reason"]),
                )

        req = CancellationRequest(
            run_id=run_id,
            requested_by=requested_by,
            reason=reason,
        )
        run = self.store.request_cancellation(run_id)

        with self._active_lock:
            active = self._active.get(run_id)
            if active is not None:
                active.cancel_event.set()
                if active.adapter is not None and active.handle is not None:
                    with contextlib.suppress(Exception):
                        active.adapter.cancel(active.handle)

        # Transition CREATED/READY directly to CANCELLED; terminal states remain untouched.
        if run.status in (RunStatus.CREATED, RunStatus.READY):
            err = RunError(
                code="CANCELLED",
                message=reason,
                category=ErrorCategory.CANCELLATION,
                retryable=False,
            )
            self.store.transition_run(
                run_id,
                RunStatus.CANCELLED,
                reason=reason,
                actor=requested_by,
                error=err,
                clear_owner=True,
            )

        if idempotency_key is not None:
            digest = hashlib.sha256(f"cancel:{run_id}:{reason}".encode()).hexdigest()
            self.store.check_or_record_idempotency(
                idempotency_key, "cancel", run_id, digest, req.to_dict()
            )

        return req

    def get_run(self, run_id: str) -> SimulationRun:
        return self.store.get_run(run_id)

    def list_runs(
        self, *, status: RunStatus | None = None, limit: int = 100
    ) -> list[SimulationRun]:
        return self.store.list_runs(status=status, limit=limit)

    def get_run_events(self, run_id: str) -> list[RunEvent]:
        return self.store.get_events(run_id)

    def get_artifacts(self, run_id: str) -> list[ArtifactManifest]:
        return self.store.get_artifacts(run_id)

    def get_attempts(self, run_id: str) -> list[RunAttempt]:
        return self.store.list_attempts(run_id)

    def get_provenance(self, run_id: str) -> list[ProvenanceRecord]:
        return self.store.get_provenance(run_id)

    def _execute_with_retries(self, run: SimulationRun, active: _ActiveExecution) -> SimulationRun:
        current_run = run
        max_attempts = current_run.spec.retry_policy.max_attempts
        fence = active.lease_token.fencing_token

        while True:
            if active.ownership_lost_event.is_set():
                return self.store.get_run(current_run.run_id)

            if self._is_cancelled(current_run.run_id, active):
                return self._finalize_pre_attempt_cancel(current_run, active)

            next_attempt_num = current_run.current_attempt + 1
            try:
                current_run = self._execute_single_attempt(current_run, next_attempt_num, active)
            except (StaleFencingTokenError, LeaseExpiredError):
                active.ownership_lost_event.set()
                return self.store.get_run(current_run.run_id)

            if active.ownership_lost_event.is_set():
                return self.store.get_run(current_run.run_id)

            if current_run.status in (RunStatus.SUCCEEDED, RunStatus.CANCELLED):
                return current_run

            last_err = current_run.last_error
            retry_policy = current_run.spec.retry_policy
            is_retryable = (
                current_run.status in RETRYABLE_TERMINAL_STATUSES
                and last_err is not None
                and last_err.retryable
                and last_err.code in retry_policy.retryable_error_codes
                and next_attempt_num < max_attempts
                and not self._is_cancelled(current_run.run_id, active)
            )
            if not is_retryable:
                return current_run

            delay = retry_policy.delay_for_attempt(next_attempt_num + 1)
            if delay > 0.0 and active.cancel_event.wait(timeout=delay):
                if active.ownership_lost_event.is_set():
                    return self.store.get_run(current_run.run_id)
                return current_run

            err_code = last_err.code if last_err is not None else "UNKNOWN"
            try:
                current_run = self.store.transition_run(
                    current_run.run_id,
                    RunStatus.READY,
                    reason=(
                        f"Scheduling retry attempt {next_attempt_num + 1}/{max_attempts} "
                        f"after retryable error {err_code}"
                    ),
                    fencing_token=fence,
                )
            except (StaleFencingTokenError, LeaseExpiredError):
                active.ownership_lost_event.set()
                return self.store.get_run(current_run.run_id)

    def _finalize_pre_attempt_cancel(
        self, run: SimulationRun, active: _ActiveExecution
    ) -> SimulationRun:
        err = RunError(
            code="CANCELLED",
            message="Run cancelled before attempt launch",
            category=ErrorCategory.CANCELLATION,
            retryable=False,
        )
        return self.store.transition_run(
            run.run_id,
            RunStatus.CANCELLED,
            reason="Cancelled prior to attempt start",
            actor="user",
            error=err,
            clear_owner=True,
            fencing_token=active.lease_token.fencing_token,
        )

    def _execute_single_attempt(
        self,
        run: SimulationRun,
        attempt_number: int,
        active: _ActiveExecution,
    ) -> SimulationRun:
        adapter = self._resolve_adapter_for_run(run.spec.adapter_name)
        desc = adapter.describe()
        fence = active.lease_token.fencing_token
        active.adapter = adapter
        active.handle = None

        attempt = self.store.create_attempt(
            run.run_id,
            attempt_number,
            active.owner_token,
            synthetic=desc.synthetic,
            fencing_token=fence,
            worker_session_id=active.lease_token.worker_session_id,
        )
        workspace_dir = Path(run.workspace_path)
        ctx = RunContext(
            run_id=run.run_id,
            attempt_number=attempt_number,
            spec=run.spec,
            workspace_dir=workspace_dir,
            cancel_event=active.cancel_event,
            synthetic=desc.synthetic,
            attempt_id=attempt.attempt_id,
            worker_session_id=active.lease_token.worker_session_id,
        )

        # PREPARING
        self.store.transition_run(
            run.run_id,
            RunStatus.PREPARING,
            reason=f"Preparing attempt {attempt_number}",
            attempt_number=attempt_number,
            fencing_token=fence,
        )
        collected_manifests: list[ArtifactManifest] = []

        try:
            prep_start = time.monotonic()
            adapter.prepare(ctx)
            if (time.monotonic() - prep_start) > run.spec.timeout_policy.prepare_timeout_seconds:
                raise ExecutionTimeoutError(
                    "prepare", run.spec.timeout_policy.prepare_timeout_seconds
                )

            if active.ownership_lost_event.is_set():
                return self.store.get_run(run.run_id)

            if self._is_cancelled(run.run_id, active):
                return self._abort_attempt(
                    run_id=run.run_id,
                    attempt_number=attempt_number,
                    attempt_started_at=attempt.started_at,
                    spec=run.spec,
                    adapter=adapter,
                    ctx=ctx,
                    handle=None,
                    target_status=RunStatus.CANCELLED,
                    error=RunError(
                        code="CANCELLED",
                        message="Cancelled during prepare phase",
                        category=ErrorCategory.CANCELLATION,
                        retryable=False,
                        attempt_number=attempt_number,
                    ),
                    manifests=collected_manifests,
                    fence=fence,
                )

            # RUNNING
            self.store.transition_run(
                run.run_id,
                RunStatus.RUNNING,
                reason=f"Launching attempt {attempt_number}",
                attempt_number=attempt_number,
                fencing_token=fence,
            )
            self.store.update_attempt(
                run.run_id,
                attempt_number,
                status=RunStatus.RUNNING,
                fencing_token=fence,
            )

            handle = adapter.launch(ctx)
            active.handle = handle
            if handle.worker_pid is not None or handle.process_identity is not None:
                self.store.update_attempt(
                    run.run_id,
                    attempt_number,
                    status=RunStatus.RUNNING,
                    worker_pid=handle.worker_pid,
                    process_identity=handle.process_identity,
                    fencing_token=fence,
                )

            run_start = time.monotonic()
            run_timeout = run.spec.timeout_policy.run_timeout_seconds

            while True:
                if active.ownership_lost_event.is_set():
                    adapter.cancel(handle)
                    self._safe_cleanup(adapter, ctx)
                    return self.store.get_run(run.run_id)

                if self._is_cancelled(run.run_id, active):
                    adapter.cancel(handle)
                    return self._abort_attempt(
                        run_id=run.run_id,
                        attempt_number=attempt_number,
                        attempt_started_at=attempt.started_at,
                        spec=run.spec,
                        adapter=adapter,
                        ctx=ctx,
                        handle=handle,
                        target_status=RunStatus.CANCELLED,
                        error=RunError(
                            code="CANCELLED",
                            message="Cancelled during execution",
                            category=ErrorCategory.CANCELLATION,
                            retryable=False,
                            attempt_number=attempt_number,
                        ),
                        manifests=collected_manifests,
                        fence=fence,
                    )

                elapsed = time.monotonic() - run_start
                if elapsed > run_timeout:
                    adapter.cancel(handle)
                    return self._abort_attempt(
                        run_id=run.run_id,
                        attempt_number=attempt_number,
                        attempt_started_at=attempt.started_at,
                        spec=run.spec,
                        adapter=adapter,
                        ctx=ctx,
                        handle=handle,
                        target_status=RunStatus.TIMED_OUT,
                        error=RunError(
                            code="EXECUTION_TIMEOUT",
                            message=f"Run timed out after {run_timeout:.3f}s",
                            category=ErrorCategory.TIMEOUT,
                            retryable=False,
                            attempt_number=attempt_number,
                        ),
                        manifests=collected_manifests,
                        fence=fence,
                    )

                poll_result = adapter.poll(handle)
                if poll_result.finished:
                    if active.ownership_lost_event.is_set():
                        self._safe_cleanup(adapter, ctx)
                        return self.store.get_run(run.run_id)
                    if self._is_cancelled(run.run_id, active):
                        return self._abort_attempt(
                            run_id=run.run_id,
                            attempt_number=attempt_number,
                            attempt_started_at=attempt.started_at,
                            spec=run.spec,
                            adapter=adapter,
                            ctx=ctx,
                            handle=handle,
                            target_status=RunStatus.CANCELLED,
                            error=RunError(
                                code="CANCELLED",
                                message="Cancelled concurrently with completion",
                                category=ErrorCategory.CANCELLATION,
                                retryable=False,
                                attempt_number=attempt_number,
                            ),
                            manifests=collected_manifests,
                            fence=fence,
                            exit_code=poll_result.exit_code,
                        )
                    if poll_result.error is not None or (
                        poll_result.exit_code is not None and poll_result.exit_code != 0
                    ):
                        err = poll_result.error or RunError(
                            code="EXECUTION_FAILED",
                            message=f"Adapter exited with code {poll_result.exit_code}",
                            category=ErrorCategory.EXECUTION,
                            retryable=False,
                            attempt_number=attempt_number,
                        )
                        return self._abort_attempt(
                            run_id=run.run_id,
                            attempt_number=attempt_number,
                            attempt_started_at=attempt.started_at,
                            spec=run.spec,
                            adapter=adapter,
                            ctx=ctx,
                            handle=handle,
                            target_status=RunStatus.FAILED,
                            error=err,
                            manifests=collected_manifests,
                            fence=fence,
                            exit_code=poll_result.exit_code,
                        )
                    break

                active.cancel_event.wait(timeout=self.poll_interval_seconds)

            # COLLECTING
            self.store.transition_run(
                run.run_id,
                RunStatus.COLLECTING,
                reason=f"Collecting artifacts for attempt {attempt_number}",
                attempt_number=attempt_number,
                fencing_token=fence,
            )
            self.store.update_attempt(
                run.run_id,
                attempt_number,
                status=RunStatus.COLLECTING,
                exit_code=0,
                fencing_token=fence,
            )

            collect_start = time.monotonic()
            declared_artifacts = adapter.collect(ctx)
            for spec_art in declared_artifacts:
                if (
                    time.monotonic() - collect_start
                ) > run.spec.timeout_policy.collect_timeout_seconds:
                    raise ExecutionTimeoutError(
                        "collect", run.spec.timeout_policy.collect_timeout_seconds
                    )
                manifest = collect_artifact(
                    workspace_dir=workspace_dir,
                    relative_path=spec_art.relative_path,
                    run_id=run.run_id,
                    attempt_number=attempt_number,
                    adapter_name=desc.name,
                    artifact_type=spec_art.artifact_type,
                    synthetic=desc.synthetic,
                    max_bytes=self.max_artifact_bytes,
                )
                self.store.register_artifact(manifest, fencing_token=fence)
                collected_manifests.append(manifest)

            collected_paths = {m.relative_path for m in collected_manifests}
            for expected in run.spec.expected_outputs:
                if expected.required and expected.relative_path not in collected_paths:
                    raise ArtifactError(
                        f"Required expected output missing: {expected.relative_path!r}"
                    )

            # SUCCEEDED
            finished_at = utc_now_iso()
            self.store.update_attempt(
                run.run_id,
                attempt_number,
                status=RunStatus.SUCCEEDED,
                finished=True,
                exit_code=0,
                fencing_token=fence,
            )
            prov = build_provenance_record(
                ueso_version=UESO_VERSION,
                run_id=run.run_id,
                attempt_number=attempt_number,
                spec=run.spec,
                adapter_name=desc.name,
                adapter_version=desc.version,
                output_manifest=tuple(collected_manifests),
                started_at=attempt.started_at,
                finished_at=finished_at,
                terminal_status=RunStatus.SUCCEEDED,
                synthetic=desc.synthetic,
            )
            self.store.save_provenance(prov, fencing_token=fence)
            self._safe_cleanup(adapter, ctx)
            return self.store.transition_run(
                run.run_id,
                RunStatus.SUCCEEDED,
                reason=f"Attempt {attempt_number} completed and artifacts registered",
                attempt_number=attempt_number,
                fencing_token=fence,
            )

        except (StaleFencingTokenError, LeaseExpiredError):
            active.ownership_lost_event.set()
            if active.handle is not None:
                with contextlib.suppress(Exception):
                    adapter.cancel(active.handle)
            self._safe_cleanup(adapter, ctx)
            raise
        except ExecutionTimeoutError as exc:
            if active.handle is not None:
                adapter.cancel(active.handle)
            return self._abort_attempt(
                run_id=run.run_id,
                attempt_number=attempt_number,
                attempt_started_at=attempt.started_at,
                spec=run.spec,
                adapter=adapter,
                ctx=ctx,
                handle=active.handle,
                target_status=RunStatus.TIMED_OUT,
                error=RunError(
                    code=exc.code,
                    message=str(exc),
                    category=ErrorCategory.TIMEOUT,
                    retryable=False,
                    attempt_number=attempt_number,
                ),
                manifests=collected_manifests,
                fence=fence,
            )
        except (ArtifactError, SecurityError) as exc:
            return self._abort_attempt(
                run_id=run.run_id,
                attempt_number=attempt_number,
                attempt_started_at=attempt.started_at,
                spec=run.spec,
                adapter=adapter,
                ctx=ctx,
                handle=active.handle,
                target_status=RunStatus.FAILED,
                error=RunError(
                    code=exc.code,
                    message=str(exc),
                    category=(
                        ErrorCategory.SECURITY
                        if isinstance(exc, SecurityError)
                        else ErrorCategory.ARTIFACT
                    ),
                    retryable=False,
                    attempt_number=attempt_number,
                ),
                manifests=collected_manifests,
                fence=fence,
            )
        except AdapterError as exc:
            return self._abort_attempt(
                run_id=run.run_id,
                attempt_number=attempt_number,
                attempt_started_at=attempt.started_at,
                spec=run.spec,
                adapter=adapter,
                ctx=ctx,
                handle=active.handle,
                target_status=RunStatus.FAILED,
                error=RunError(
                    code=exc.code,
                    message=str(exc),
                    category=ErrorCategory(exc.category),
                    retryable=exc.retryable,
                    attempt_number=attempt_number,
                ),
                manifests=collected_manifests,
                fence=fence,
            )
        except UESOError as exc:
            return self._abort_attempt(
                run_id=run.run_id,
                attempt_number=attempt_number,
                attempt_started_at=attempt.started_at,
                spec=run.spec,
                adapter=adapter,
                ctx=ctx,
                handle=active.handle,
                target_status=RunStatus.FAILED,
                error=RunError(
                    code=exc.code,
                    message=str(exc),
                    category=ErrorCategory.INTERNAL,
                    retryable=False,
                    attempt_number=attempt_number,
                ),
                manifests=collected_manifests,
                fence=fence,
            )

    def _abort_attempt(
        self,
        *,
        run_id: str,
        attempt_number: int,
        attempt_started_at: str,
        spec: SimulationRunSpec,
        adapter: SolverAdapter,
        ctx: RunContext,
        handle: RunHandle | None,
        target_status: RunStatus,
        error: RunError,
        manifests: list[ArtifactManifest],
        fence: FencingToken,
        exit_code: int | None = None,
    ) -> SimulationRun:
        desc = adapter.describe()
        finished_at = utc_now_iso()
        self.store.update_attempt(
            run_id,
            attempt_number,
            status=target_status,
            finished=True,
            exit_code=exit_code,
            error=error,
            fencing_token=fence,
        )
        prov = build_provenance_record(
            ueso_version=UESO_VERSION,
            run_id=run_id,
            attempt_number=attempt_number,
            spec=spec,
            adapter_name=desc.name,
            adapter_version=desc.version,
            output_manifest=tuple(manifests),
            started_at=attempt_started_at,
            finished_at=finished_at,
            terminal_status=target_status,
            synthetic=desc.synthetic,
        )
        self.store.save_provenance(prov, fencing_token=fence)
        self._safe_cleanup(adapter, ctx)
        return self.store.transition_run(
            run_id,
            target_status,
            reason=error.message,
            attempt_number=attempt_number,
            error=error,
            fencing_token=fence,
        )

    def _is_cancelled(self, run_id: str, active: _ActiveExecution) -> bool:
        if active.cancel_event.is_set():
            return True
        if self.store.get_run(run_id).cancellation_requested:
            active.cancel_event.set()
            return True
        return False

    @staticmethod
    def _safe_cleanup(adapter: SolverAdapter, ctx: RunContext) -> None:
        with contextlib.suppress(Exception):
            adapter.cleanup(ctx)
