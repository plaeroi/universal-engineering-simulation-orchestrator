"""Real and boundary-double ecosystem integration adapters for EWE, ICD, UEAB, and EVVE."""

from __future__ import annotations

import hashlib
import importlib
import json
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast

from ueso.contracts import (
    ComputeReservationRecord,
    ParameterEntry,
    ReservationState,
    RunResources,
    RunStatus,
    SimulationOutput,
    SimulationRunSpec,
)
from ueso.errors import (
    ArtifactError,
    ComputeAdmissionRejectedError,
    RunNotFoundError,
    UESOError,
    ValidationError,
)
from ueso.integrations.contracts import (
    ArtifactExchangeReceipt,
    ComputePlacementOutcome,
    EndToEndWorkflowReport,
    EVVEVerificationOutcome,
    IntegrationTraceEvent,
    WorkflowSubmissionReceipt,
    WorkflowSubmissionRequest,
    compute_placement_resources_valid,
)

if TYPE_CHECKING:
    import types

    from ueso.orchestrator import Orchestrator


class IntegrationUnavailableError(UESOError):
    """Raised when a live upstream package is not installed/importable."""

    def __init__(self, component: str, detail: str) -> None:
        super().__init__(
            f"Upstream component {component!r} unavailable: {detail}",
            code="INTEGRATION_UNAVAILABLE",
        )
        self.component = component


def _try_import(module_name: str) -> types.ModuleType | None:
    try:
        return importlib.import_module(module_name)
    except Exception:
        return None


class WorkflowEngineIntegration:
    """Integrates Engineering Workflow Engine (ewe) task submissions with UESO."""

    def __init__(self, orchestrator: Orchestrator) -> None:
        self._orch = orchestrator

    @staticmethod
    def is_live_ewe_available() -> bool:
        return _try_import("ewe") is not None

    def _compile_ewe_plan(
        self,
        request: WorkflowSubmissionRequest,
        handler: Any | None = None,
    ) -> tuple[Any, Any] | None:
        """Compile a real EWE ExecutionPlan for a UESO simulation task."""
        ewe_models = _try_import("ewe.models.workflow")
        ewe_external = _try_import("ewe.registry.external")
        ewe_planner = _try_import("ewe.planning.planner")
        ewe_engine = _try_import("ewe.runtime.engine")
        ewe_reg_contracts = _try_import("ewe.registry.contracts")
        ewe_ports = _try_import("ewe.contracts.ports")
        if (
            ewe_models is None
            or ewe_planner is None
            or ewe_engine is None
            or ewe_reg_contracts is None
            or ewe_ports is None
        ):
            return None

        wf_cls = ewe_models.WorkflowDefinition
        node_cls = ewe_models.WorkflowNode
        if ewe_external is None or not hasattr(ewe_external, "BoundExternalRegistry"):
            raise IntegrationUnavailableError("ewe", "BoundExternalRegistry is required")
        compile_fn = ewe_planner.compile_execution_plan

        op_spec = ewe_reg_contracts.OperationSpec(
            operation_id="ueso.orchestrate_simulation",
            version="1.0.0",
            name="UESO Orchestrated Simulation",
            description=(
                "Coordinates ICD admission, UESO execution, UEAB exchange, and EVVE verification."
            ),
            category=ewe_reg_contracts.OperationCategory.EXTERNAL_INTEGRATION,
            side_effect=ewe_reg_contracts.SideEffectClass.EXTERNAL_INTERACTION,
            determinism=ewe_reg_contracts.DeterminismLevel.NON_DETERMINISTIC,
            inputs=(),
            outputs=(
                ewe_ports.PortSpec(
                    name="status",
                    port_type=ewe_ports.PortType.STRING,
                ),
            ),
        )

        def _noop_handler(_inputs: dict[str, Any], _config: dict[str, Any]) -> dict[str, Any]:
            return {"status": "PREPARED"}

        node = node_cls(
            node_id=request.task_id,
            operation_id="ueso.orchestrate_simulation",
            operation_version="1.0.0",
            display_name=request.spec_name,
            input_bindings={},
        )
        wf_def = wf_cls(
            workflow_id=request.workflow_id,
            name=f"ueso-{request.workflow_id}",
            nodes=(node,),
        )
        registry = ewe_external.BoundExternalRegistry(
            wf_def, op_spec, handler if handler is not None else _noop_handler
        )
        plan = compile_fn(wf_def, registry)
        return plan, ewe_engine.execute_plan

    def submit_and_run(
        self,
        request: WorkflowSubmissionRequest,
        *,
        execute: bool = True,
    ) -> WorkflowSubmissionReceipt:
        """Accept a workflow task, enforce idempotent run mapping, optionally run via EWE."""
        if not request.workflow_id.strip() or not request.task_id.strip():
            raise ValidationError("workflow_id and task_id must be non-empty")

        task_hash = hashlib.sha256(f"{request.workflow_id}:{request.task_id}".encode()).hexdigest()[
            :14
        ]
        run_id = f"wf_{task_hash}"
        params = tuple(ParameterEntry(k, v) for k, v in request.parameters)
        spec = SimulationRunSpec(
            name=request.spec_name,
            adapter_name=request.plugin_id,
            parameters=params,
            labels=(("workflow_id", request.workflow_id), ("task_id", request.task_id)),
        )

        # Idempotent correlation: if run_id already exists, reuse it if spec_digest matches.
        try:
            existing = self._orch.get_run(run_id)
        except RunNotFoundError:
            run = self._orch.create_run(spec, run_id=run_id)
            run = self._orch.validate_run(run.run_id)
        else:
            if existing.spec_digest != spec.compute_digest():
                raise ValidationError(
                    f"Workflow task {request.workflow_id}:{request.task_id} "
                    f"conflicts with existing run {run_id!r}"
                )
            run = existing

        ewe_plan_id: str | None = None
        ewe_state: str | None = None
        live_ewe = False

        if not execute:
            compiled = self._compile_ewe_plan(request)
            if compiled is not None:
                plan, _execute_fn = compiled
                live_ewe = True
                ewe_plan_id = str(plan.plan_id)
                ewe_state = "PREPARED"
        else:
            captured_exc: BaseException | None = None

            def _ueso_handler(_inputs: dict[str, Any], _config: dict[str, Any]) -> dict[str, Any]:
                nonlocal run, captured_exc
                try:
                    if run.status == RunStatus.READY:
                        run = self._orch.start_run(
                            run.run_id, idempotency_key=request.idempotency_key
                        )
                except BaseException as exc:
                    captured_exc = exc
                    raise
                # A returned status string alone counts as successful execution
                # in EWE. Keep the exact process status in the UESO receipt.
                if run.status != RunStatus.SUCCEEDED:
                    raise RuntimeError(f"UESO run {run.run_id} ended with {run.status.value}")
                return {"status": run.status.value}

            compiled = self._compile_ewe_plan(request, handler=_ueso_handler)
            if compiled is not None:
                plan, execute_fn = compiled
                live_ewe = True
                ewe_plan_id = str(plan.plan_id)
                ewe_result = execute_fn(plan)
                ewe_state = str(ewe_result.state.value)
                if captured_exc is not None:
                    raise captured_exc
                run = self._orch.get_run(run.run_id)
            elif run.status == RunStatus.READY:
                run = self._orch.start_run(run.run_id, idempotency_key=request.idempotency_key)

        arts = self._orch.get_artifacts(run.run_id)
        return WorkflowSubmissionReceipt(
            workflow_id=request.workflow_id,
            task_id=request.task_id,
            run_id=run.run_id,
            status=run.status,
            artifact_ids=tuple(a.artifact_id for a in arts),
            live_ewe_detected=live_ewe,
            ewe_plan_id=ewe_plan_id,
            ewe_state=ewe_state,
        )


class PlacementProviderProtocol(Protocol):
    """Protocol for Compute Dispatcher placement doubles when live ICD is unavailable."""

    def place(self, run_id: str, resources: RunResources) -> ComputePlacementOutcome: ...


class ComputeDispatcherIntegration:
    """Translates UESO RunResources to Intelligent Compute Dispatcher (icd) Scheduler."""

    @staticmethod
    def is_live_icd_available() -> bool:
        return _try_import("icd") is not None

    def reserve_placement(
        self,
        run_id: str,
        resources: RunResources,
        *,
        scheduler: object | None = None,
        cluster_capacity: tuple[int, int, int] = (8, 16384, 8),
        fallback_provider: PlacementProviderProtocol | None = None,
        _assignment_id: str | None = None,
    ) -> tuple[ComputePlacementOutcome, object | None]:
        """Request compute admission and hold reservation in ICD Scheduler until released."""
        if not compute_placement_resources_valid(resources):
            raise ValidationError("Invalid RunResources for placement")

        icd_contracts = _try_import("icd.contracts")
        icd_scheduler = _try_import("icd.scheduler")
        if icd_contracts is not None and icd_scheduler is not None:
            req_cls = icd_contracts.ResourceRequest
            job_cls = icd_contracts.JobDefinition
            sched_cls = icd_scheduler.Scheduler

            cap_req = req_cls(
                cpu_cores=cluster_capacity[0],
                memory_mb=cluster_capacity[1],
                slots=cluster_capacity[2],
            )
            job_req = req_cls(
                cpu_cores=resources.cpu_cores,
                memory_mb=resources.memory_mb,
                slots=1,
            )
            active_sched = cast(
                "Any",
                scheduler
                if scheduler is not None
                else sched_cls(capacity=cap_req, queue_capacity=64, policy="fifo"),
            )
            job = job_cls(
                workload="cpu",
                parameters={},
                id=_assignment_id or f"icd_{run_id}",
                resources=job_req,
            )
            admission = _try_import("icd.admission")
            if admission is None:
                raise IntegrationUnavailableError("icd", "Atomic admission API required")
            try:
                submitted_id = admission.submit_immediate(active_sched, job)
            except ValueError as exc:
                return (
                    ComputePlacementOutcome(
                        run_id=run_id,
                        worker_id="icd_scheduler",
                        accepted=False,
                        cpu_cores=resources.cpu_cores,
                        memory_mb=resources.memory_mb,
                        reason=f"Insufficient capacity in ICD Scheduler ({exc})",
                        live_icd_used=True,
                        assignment_id=None,
                    ),
                    None,
                )
            if submitted_id is None:
                return (
                    ComputePlacementOutcome(
                        run_id=run_id,
                        worker_id="icd_scheduler",
                        accepted=False,
                        cpu_cores=resources.cpu_cores,
                        memory_mb=resources.memory_mb,
                        reason=(
                            f"Insufficient available capacity in ICD Scheduler "
                            f"(requested cpu={resources.cpu_cores}, mem={resources.memory_mb})"
                        ),
                        live_icd_used=True,
                        assignment_id=submitted_id,
                    ),
                    None,
                )

            return (
                ComputePlacementOutcome(
                    run_id=run_id,
                    worker_id="icd_scheduler_local",
                    accepted=True,
                    cpu_cores=int(job_req.cpu_cores),
                    memory_mb=int(job_req.memory_mb),
                    reason="Admitted and reserved via live icd.scheduler.Scheduler",
                    live_icd_used=True,
                    assignment_id=submitted_id,
                ),
                active_sched,
            )

        if fallback_provider is not None:
            return fallback_provider.place(run_id, resources), None

        raise IntegrationUnavailableError(
            "intelligent-compute-dispatcher",
            "icd package (and pydantic/numpy) not importable in current environment",
        )

    @staticmethod
    def release_placement(
        scheduler: object | None,
        assignment_id: str | None,
        terminal_status: RunStatus,
    ) -> str | None:
        """Return the scheduler's confirmed terminal outcome, if available."""
        if scheduler is None or assignment_id is None:
            return None
        icd_contracts = _try_import("icd.contracts")
        admission = _try_import("icd.admission")
        if icd_contracts is None or admission is None:
            return None
        status_enum = icd_contracts.JobStatus
        if terminal_status == RunStatus.SUCCEEDED:
            icd_status = status_enum.SUCCEEDED
        elif terminal_status == RunStatus.CANCELLED:
            icd_status = status_enum.CANCELLED
        else:
            icd_status = status_enum.FAILED
        actual = admission.finish_assignment(scheduler, assignment_id, icd_status)
        return str(actual.value) if actual is not None else None

    def request_placement(
        self,
        run_id: str,
        resources: RunResources,
        *,
        cluster_capacity: tuple[int, int, int] = (8, 16384, 8),
        fallback_provider: PlacementProviderProtocol | None = None,
    ) -> ComputePlacementOutcome:
        """One-shot placement check that immediately releases reservation."""
        outcome, sched = self.reserve_placement(
            run_id,
            resources,
            cluster_capacity=cluster_capacity,
            fallback_provider=fallback_provider,
        )
        if sched is not None and outcome.assignment_id is not None:
            self.release_placement(sched, outcome.assignment_id, RunStatus.SUCCEEDED)
        return outcome

    def reserve_durable(
        self,
        orchestrator: Orchestrator,
        run_id: str,
        attempt_number: int,
        resources: RunResources,
        *,
        scheduler: object | None = None,
        cluster_capacity: tuple[int, int, int] = (8, 16384, 8),
        fallback_provider: PlacementProviderProtocol | None = None,
    ) -> tuple[ComputePlacementOutcome, object | None, ComputeReservationRecord]:
        """Persist REQUESTED reservation before ICD admission, then transition to ADMITTED."""
        orchestrator.get_run(run_id)
        if self.is_live_icd_available() and _try_import("icd.admission") is None:
            raise IntegrationUnavailableError("icd", "Atomic admission API required")
        session = orchestrator.ensure_worker_session()
        lease = orchestrator.store.get_run_lease(run_id)
        fencing_epoch = lease.fencing_epoch if lease is not None else 0
        # Commit the correlation ID before admission so a lost acknowledgement
        # can be reconciled without guessing from the run name.
        assignment_id = f"icd_{uuid.uuid4().hex}" if self.is_live_icd_available() else None
        rec = orchestrator.store.create_reservation(
            assignment_id=assignment_id,
            run_id=run_id,
            attempt_number=attempt_number,
            worker_id="pending",
            resources=resources,
            owner_session_id=session.session_id,
            fencing_epoch=fencing_epoch,
            state=ReservationState.REQUESTED,
        )
        outcome, active_sched = self.reserve_placement(
            run_id,
            resources,
            _assignment_id=assignment_id,
            scheduler=scheduler,
            cluster_capacity=cluster_capacity,
            fallback_provider=fallback_provider,
        )
        if outcome.accepted:
            rec, _ = orchestrator.store.transition_reservation(
                rec.reservation_id,
                ReservationState.ADMITTED,
                owner_session_id=session.session_id,
                fencing_epoch=rec.fencing_epoch,
                assignment_id=outcome.assignment_id,
                worker_id=outcome.worker_id,
            )
        else:
            rec, _ = orchestrator.store.transition_reservation(
                rec.reservation_id,
                ReservationState.RELEASED,
                owner_session_id=session.session_id,
                fencing_epoch=rec.fencing_epoch,
                assignment_id=outcome.assignment_id,
                worker_id=outcome.worker_id,
                release_outcome="ADMISSION_REJECTED",
                failure_classification="CAPACITY_OR_POLICY_REJECTED",
            )
        return outcome, active_sched, rec

    def release_durable(
        self,
        orchestrator: Orchestrator,
        reservation: ComputeReservationRecord,
        scheduler: object | None,
        terminal_status: RunStatus,
    ) -> ComputeReservationRecord:
        """Idempotently release a durable reservation with fencing and double-release protection."""
        session = orchestrator.ensure_worker_session()
        current, already_terminal = orchestrator.store.transition_reservation(
            reservation.reservation_id,
            ReservationState.RELEASE_PENDING,
            owner_session_id=session.session_id,
            fencing_epoch=reservation.fencing_epoch,
        )
        if already_terminal:
            return current
        # Pre-UUID durable records can alias another scheduler's live job.
        legacy = current.assignment_id == f"icd_{current.run_id}"
        actual = (
            None
            if legacy
            else self.release_placement(scheduler, current.assignment_id, terminal_status)
        )
        if actual is None:
            unresolved, _ = orchestrator.store.transition_reservation(
                current.reservation_id,
                ReservationState.RECONCILIATION_REQUIRED,
                owner_session_id=session.session_id,
                fencing_epoch=current.fencing_epoch,
                failure_classification=(
                    "LEGACY_ASSIGNMENT_UNVERIFIED"
                    if legacy
                    else "EXTERNAL_SCHEDULER_STATE_UNVERIFIED"
                ),
            )
            return unresolved
        released, _ = orchestrator.store.transition_reservation(
            current.reservation_id,
            ReservationState.RELEASED,
            owner_session_id=session.session_id,
            fencing_epoch=current.fencing_epoch,
            release_outcome=f"RELEASED_{actual}",
        )
        return released

    def reconcile_reservations(
        self,
        orchestrator: Orchestrator,
        *,
        scheduler: object | None = None,
    ) -> list[ComputeReservationRecord]:
        """Reconcile unresolved reservations honestly against live scheduler state if available."""
        orchestrator.recover_interrupted_runs()
        updated: list[ComputeReservationRecord] = []
        icd_contracts = _try_import("icd.contracts")
        for res in orchestrator.store.list_reservations(unresolved_only=True):
            # Recovery leaves reservations under a live lease untouched.
            if res.state != ReservationState.RECONCILIATION_REQUIRED:
                continue
            if (
                res.assignment_id == f"icd_{res.run_id}"
                or orchestrator.store.get_run_reconciliation_required(res.run_id)
            ):
                updated.append(res)
                continue

            states_map = getattr(scheduler, "states", None) if scheduler is not None else None
            if (
                isinstance(states_map, dict)
                and res.assignment_id is not None
                and res.assignment_id in states_map
                and icd_contracts is not None
            ):
                cur_state = states_map[res.assignment_id]
                if cur_state in icd_contracts.TERMINAL:
                    rec, _ = orchestrator.store.transition_reservation(
                        res.reservation_id,
                        ReservationState.RELEASED,
                        owner_session_id=res.owner_session_id,
                        fencing_epoch=res.fencing_epoch,
                        release_outcome="ALREADY_TERMINAL_IN_SCHEDULER",
                        reconcile=True,
                    )
                else:
                    actual = self.release_placement(scheduler, res.assignment_id, RunStatus.FAILED)
                    if actual is None:
                        updated.append(res)
                        continue
                    rec, _ = orchestrator.store.transition_reservation(
                        res.reservation_id,
                        ReservationState.RELEASED,
                        owner_session_id=res.owner_session_id,
                        fencing_epoch=res.fencing_epoch,
                        release_outcome="RECONCILED_AND_RELEASED",
                        reconcile=True,
                    )
                updated.append(rec)
            else:
                updated.append(res)
        return updated


class ArtifactBridgeIntegration:
    """Exchanges UESO ArtifactManifest entries with Universal Engineering Artifact Bridge (ueab)."""

    @staticmethod
    def is_live_ueab_available() -> bool:
        return _try_import("ueab") is not None

    def exchange_run_artifacts(
        self,
        orchestrator: Orchestrator,
        run_id: str,
    ) -> tuple[ArtifactExchangeReceipt, ...]:
        run = orchestrator.get_run(run_id)
        manifests = orchestrator.get_artifacts(run_id)
        if not manifests:
            raise ArtifactError(f"No registered artifacts found for run {run_id!r}")

        ueab_contracts = _try_import("ueab.contracts")
        live_ueab = ueab_contracts is not None
        ws = Path(run.workspace_path)
        receipts: list[ArtifactExchangeReceipt] = []

        for m in manifests:
            file_path = ws / m.relative_path
            if not file_path.exists() or not file_path.is_file():
                raise ArtifactError(
                    f"Artifact missing on disk during bridge exchange: {m.relative_path!r}"
                )
            actual_sha = hashlib.sha256(file_path.read_bytes()).hexdigest()
            if actual_sha != m.sha256:
                raise ArtifactError(
                    f"SHA-256 mismatch during bridge exchange for {m.relative_path!r}"
                )

            diag = "Verified SHA-256 locally"
            validated = True
            if live_ueab:
                checksum_cls = getattr(ueab_contracts, "Checksum", None)
                if checksum_cls is not None:
                    chk = checksum_cls(algorithm="sha256", digest=m.sha256)
                    diag = (
                        f"Verified via live ueab.contracts.Checksum "
                        f"({chk.algorithm}:{chk.digest[:12]})"
                    )

            receipts.append(
                ArtifactExchangeReceipt(
                    run_id=run_id,
                    attempt_number=m.attempt_number,
                    artifact_id=m.artifact_id,
                    relative_path=m.relative_path,
                    sha256=m.sha256,
                    ueab_validated=validated,
                    live_ueab_used=live_ueab,
                    diagnostics=diag,
                )
            )
        return tuple(receipts)


class EVVEIntegration:
    """Submits UESO run outputs to Engineering Verification & Validation Engine (evve)."""

    @staticmethod
    def is_live_evve_available() -> bool:
        return _try_import("evve") is not None

    def verify_numeric_output(
        self,
        orchestrator: Orchestrator,
        run_id: str,
        *,
        observed_values: tuple[float, ...],
        reference_values: tuple[float, ...],
        relative_tolerance: float = 1e-6,
        absolute_tolerance: float | None = None,
    ) -> EVVEVerificationOutcome:
        run = orchestrator.get_run(run_id)
        if len(observed_values) == 0 or len(observed_values) != len(reference_values):
            raise ValidationError(
                "observed_values and reference_values must be non-empty and equal length"
            )

        evve_engine = _try_import("evve.core.engine")
        evve_cases = _try_import("evve.contracts.cases")
        evve_datasets = _try_import("evve.contracts.datasets")
        evve_tol = _try_import("evve.contracts.tolerances")

        if (
            evve_engine is not None
            and evve_cases is not None
            and evve_datasets is not None
            and evve_tol is not None
        ):
            ds_cls = evve_datasets.VerificationDataset
            case_cls = evve_cases.VerificationCase
            cat_enum = evve_cases.VerificationCategory
            tol_cls = evve_tol.TolerancePolicy
            mode_enum = evve_tol.ComparisonMode
            verify_fn = evve_engine.verify_case

            x_coords = tuple(float(i) for i in range(len(observed_values)))
            sim_ds = ds_cls(
                dataset_id=f"sim_{run_id}",
                independent=x_coords,
                dependent=observed_values,
                independent_unit="1",
                dependent_unit="1",
            )
            ref_ds = ds_cls(
                dataset_id=f"ref_{run_id}",
                independent=x_coords,
                dependent=reference_values,
                independent_unit="1",
                dependent_unit="1",
            )
            tol_policy = (
                tol_cls(mode=mode_enum.ABSOLUTE, atol=absolute_tolerance, rtol=0.0)
                if absolute_tolerance is not None
                else tol_cls(mode=mode_enum.RELATIVE, rtol=relative_tolerance, atol=0.0)
            )
            case = case_cls(
                case_id=f"evve_{run_id}",
                case_name=f"UESO verification {run_id}",
                category=cat_enum.REFERENCE_DATA_COMPARISON,
                candidate=sim_ds,
                reference_dataset=ref_ds,
                tolerance_policy=tol_policy,
            )
            result, evidence = verify_fn(case)
            ev_digest = hashlib.sha256(
                json.dumps(
                    {
                        "case_id": case.case_id,
                        "classification": str(result.classification),
                        "evidence_id": getattr(evidence, "evidence_id", "evve"),
                    },
                    sort_keys=True,
                ).encode()
            ).hexdigest()
            return EVVEVerificationOutcome(
                run_id=run_id,
                attempt_number=run.current_attempt,
                orchestration_status=run.status,
                evve_verdict=str(result.classification.value),
                evve_version=str(getattr(evve_engine, "EVVE_VERSION", "unknown")),
                live_evve_used=True,
                evidence_digest=ev_digest,
                summary=f"Live EVVE verify_case verdict: {result.classification.value}",
            )

        raise IntegrationUnavailableError(
            "evve",
            "evve package not importable in current environment",
        )


def run_end_to_end_integration(
    orchestrator: Orchestrator,
    *,
    workflow_id: str,
    task_id: str,
    cluster_capacity: tuple[int, int, int] = (8, 16384, 8),
    scheduler: object | None = None,
    require_compute_admission: bool = True,
    placement_fallback: PlacementProviderProtocol | None = None,
    require_scientific_acceptance: bool = False,
    observed_values: tuple[float, ...] = (1.0, 2.0, 3.0),
    reference_values: tuple[float, ...] = (1.0, 2.0, 3.0),
    parameters: tuple[tuple[str, str | int | float | bool], ...] = (
        ("seed_value", 42.0),
        ("delay_seconds", 0.01),
    ),
) -> EndToEndWorkflowReport:
    """Execute the ordered 5-component pipeline: EWE -> ICD -> UESO -> UEAB -> EVVE."""
    wf = WorkflowEngineIntegration(orchestrator)
    disp = ComputeDispatcherIntegration()
    bridge = ArtifactBridgeIntegration()
    evve_int = EVVEIntegration()
    trace: list[IntegrationTraceEvent] = []
    corr_id = f"e2e_{workflow_id}_{task_id}_{int(time.time() * 1000)}"

    def _record(
        stage: str,
        component: str,
        run_id: str,
        attempt_number: int | None,
        outcome: str,
        duration_ms: float,
        error_code: str | None = None,
    ) -> None:
        seq = len(trace) + 1
        ev = IntegrationTraceEvent(
            sequence_number=seq,
            stage=stage,
            component=component,
            run_id=run_id,
            attempt_number=attempt_number,
            outcome=outcome,
            duration_ms=duration_ms,
        )
        trace.append(ev)
        orchestrator.store.append_integration_journal(
            correlation_id=corr_id,
            sequence_number=seq,
            stage=stage,
            component=component,
            run_id=run_id,
            attempt_number=attempt_number if attempt_number is not None else 0,
            outcome=outcome,
            error_code=error_code,
            duration_ms=duration_ms,
        )

    t_start = time.monotonic()

    # 1. UESO run registration/validation + EWE workflow compilation
    t0 = time.monotonic()
    req = WorkflowSubmissionRequest(
        workflow_id=workflow_id,
        task_id=task_id,
        plugin_id="org.ueso.reference-mock",
        spec_name="e2e-reference-sim",
        parameters=parameters,
        idempotency_key=f"e2e_{workflow_id}_{task_id}",
    )
    pre_receipt = wf.submit_and_run(req, execute=False)
    ewe_ms = round((time.monotonic() - t0) * 1000.0, 3)
    run = orchestrator.get_run(pre_receipt.run_id)
    _record(
        "workflow_accepted_and_validated",
        "ewe" if pre_receipt.live_ewe_detected else "ueso.workflow_boundary",
        run.run_id,
        None,
        run.status.value,
        ewe_ms,
    )

    placement: ComputePlacementOutcome | None = None
    reservation: ComputeReservationRecord | None = None
    final_run = run
    art_receipts: tuple[ArtifactExchangeReceipt, ...] = ()
    evve_out: EVVEVerificationOutcome | None = None
    icd_ms = 0.0
    ueso_ms = 0.0
    ueab_ms = 0.0
    evve_ms = 0.0
    captured_exc: BaseException | None = None

    def _execute_pipeline_body(_inputs: dict[str, Any], _config: dict[str, Any]) -> dict[str, Any]:
        nonlocal placement, reservation, final_run, art_receipts, evve_out
        nonlocal icd_ms, ueso_ms, ueab_ms, evve_ms, captured_exc

        # 2. ICD compute admission & durable reservation BEFORE solver launch
        t1 = time.monotonic()
        try:
            placement, active_sched, reservation = disp.reserve_durable(
                orchestrator,
                run.run_id,
                run.current_attempt + 1,
                run.spec.resources,
                scheduler=scheduler,
                cluster_capacity=cluster_capacity,
                fallback_provider=placement_fallback,
            )
        except BaseException as exc:
            captured_exc = exc
            raise
        icd_ms = round((time.monotonic() - t1) * 1000.0, 3)
        _record(
            "compute_admission",
            "icd" if placement.live_icd_used else "ueso.placement_double",
            run.run_id,
            None,
            "ADMITTED" if placement.accepted else "REJECTED",
            icd_ms,
            error_code=None if placement.accepted else "COMPUTE_ADMISSION_REJECTED",
        )
        if require_compute_admission and not placement.accepted:
            err = ComputeAdmissionRejectedError(placement.reason)
            captured_exc = err
            raise err

        # 3. UESO authorized solver execution + guaranteed durable ICD reservation release
        t2 = time.monotonic()
        try:
            if run.status == RunStatus.READY:
                final_run = orchestrator.start_run(run.run_id, idempotency_key=req.idempotency_key)
        except BaseException as exc:
            captured_exc = exc
            final_run = orchestrator.get_run(run.run_id)
            raise
        finally:
            if reservation is not None and reservation.state != ReservationState.RELEASED:
                reservation = disp.release_durable(
                    orchestrator, reservation, active_sched, final_run.status
                )
        ueso_ms = round((time.monotonic() - t2) * 1000.0, 3)
        _record(
            "solver_execution_and_release",
            "ueso.orchestrator",
            final_run.run_id,
            final_run.current_attempt,
            final_run.status.value,
            ueso_ms,
        )

        # 4. UEAB artifact exchange
        t3 = time.monotonic()
        try:
            art_receipts = bridge.exchange_run_artifacts(orchestrator, final_run.run_id)
        except BaseException as exc:
            captured_exc = exc
            raise
        ueab_ms = round((time.monotonic() - t3) * 1000.0, 3)
        _record(
            "artifact_exchange",
            "ueab" if all(r.live_ueab_used for r in art_receipts) else "ueso.ueab_double",
            final_run.run_id,
            final_run.current_attempt,
            "VALIDATED",
            ueab_ms,
        )

        # 5. EVVE independent verification
        t4 = time.monotonic()
        evve_out = evve_int.verify_numeric_output(
            orchestrator,
            final_run.run_id,
            observed_values=observed_values,
            reference_values=reference_values,
        )
        evve_ms = round((time.monotonic() - t4) * 1000.0, 3)
        _record(
            "scientific_verification",
            "evve" if evve_out.live_evve_used else "ueso.evve_double",
            final_run.run_id,
            final_run.current_attempt,
            evve_out.evve_verdict,
            evve_ms,
        )
        if require_scientific_acceptance and evve_out.evve_verdict.upper() != "PASS":
            ewe_exc_mod = _try_import("ewe.exceptions")
            if ewe_exc_mod is not None:
                raise ewe_exc_mod.ExecutionError(
                    f"EVVE scientific verification rejected run {final_run.run_id}"
                )
            raise ValidationError(f"EVVE scientific verification rejected run {final_run.run_id}")
        return {"status": final_run.status.value}

    compiled = wf._compile_ewe_plan(req, handler=_execute_pipeline_body)
    ewe_plan_id = pre_receipt.ewe_plan_id
    ewe_state = pre_receipt.ewe_state
    if compiled is not None:
        plan, execute_fn = compiled
        ewe_plan_id = str(plan.plan_id)
        ewe_result = execute_fn(plan)
        ewe_state = str(ewe_result.state.value)
        if captured_exc is not None:
            raise captured_exc
    else:
        _execute_pipeline_body({}, {})

    assert placement is not None
    assert evve_out is not None
    artifacts = tuple(orchestrator.get_artifacts(final_run.run_id))
    final_receipt = WorkflowSubmissionReceipt(
        workflow_id=pre_receipt.workflow_id,
        task_id=pre_receipt.task_id,
        run_id=final_run.run_id,
        status=final_run.status,
        artifact_ids=tuple(a.artifact_id for a in artifacts),
        live_ewe_detected=pre_receipt.live_ewe_detected,
        ewe_plan_id=ewe_plan_id,
        ewe_state=ewe_state,
    )

    total_ms = round((time.monotonic() - t_start) * 1000.0, 3)
    prov = orchestrator.get_provenance(final_run.run_id)

    consistent = (
        final_receipt.run_id == final_run.run_id == placement.run_id == evve_out.run_id
        and all(a.run_id == final_run.run_id for a in artifacts)
        and all(r.run_id == final_run.run_id for r in art_receipts)
        and len(prov) == 1
        and prov[0].run_id == final_run.run_id
    )

    real_comps: list[str] = ["ueso.orchestrator"]
    mocked_comps: list[str] = ["org.ueso.reference-mock (deterministic test fixture)"]
    if final_receipt.live_ewe_detected:
        real_comps.append("ewe")
    else:
        mocked_comps.append("ewe (boundary adapter)")
    if placement.live_icd_used:
        real_comps.append("icd")
    else:
        mocked_comps.append("icd (fallback placement double)")
    if all(r.live_ueab_used for r in art_receipts):
        real_comps.append("ueab")
    else:
        mocked_comps.append("ueab (local SHA-256 double)")
    if evve_out.live_evve_used:
        real_comps.append("evve")
    else:
        mocked_comps.append("evve (mock)")

    sci_ok = evve_out.evve_verdict.upper() == "PASS"
    wf_ok = final_run.status == RunStatus.SUCCEEDED and (
        not require_scientific_acceptance or sci_ok
    )

    return EndToEndWorkflowReport(
        workflow_receipt=final_receipt,
        placement_outcome=placement,
        artifacts=artifacts,
        artifact_exchange_receipts=art_receipts,
        evve_outcome=evve_out,
        provenance_count=len(prov),
        all_identifiers_consistent=consistent,
        real_components=tuple(real_comps),
        mocked_components=tuple(mocked_comps),
        stage_latencies_ms=(
            ("ewe_precheck_ms", ewe_ms),
            ("icd_admission_ms", icd_ms),
            ("ueso_execution_ms", ueso_ms),
            ("ueab_exchange_ms", ueab_ms),
            ("evve_verify_ms", evve_ms),
            ("total_e2e_ms", total_ms),
        ),
        trace_events=tuple(trace),
        reservation_id=reservation.reservation_id if reservation is not None else None,
        reservation_state=reservation.state.value if reservation is not None else None,
        scientific_accepted=sci_ok,
        workflow_accepted=wf_ok,
    )


def run_scientific_burgers_workflow(
    orchestrator: Orchestrator,
    *,
    workflow_id: str,
    task_id: str,
    burgers_config: dict[str, Any] | None = None,
    relative_tolerance: float = 5e-3,
    require_scientific_acceptance: bool = True,
    cluster_capacity: tuple[int, int, int] = (8, 16384, 8),
    scheduler: object | None = None,
) -> EndToEndWorkflowReport:
    """Execute a 5-component workflow running the real NumPy 1D Burgers solver via local-process."""
    import numpy as np

    wf = WorkflowEngineIntegration(orchestrator)
    disp = ComputeDispatcherIntegration()
    bridge = ArtifactBridgeIntegration()
    evve_int = EVVEIntegration()
    trace: list[IntegrationTraceEvent] = []
    corr_id = f"sci_{workflow_id}_{task_id}_{int(time.time() * 1000)}"

    def _record(
        stage: str,
        component: str,
        run_id: str,
        attempt_number: int | None,
        outcome: str,
        duration_ms: float,
        error_code: str | None = None,
    ) -> None:
        seq = len(trace) + 1
        ev = IntegrationTraceEvent(
            sequence_number=seq,
            stage=stage,
            component=component,
            run_id=run_id,
            attempt_number=attempt_number,
            outcome=outcome,
            duration_ms=duration_ms,
        )
        trace.append(ev)
        orchestrator.store.append_integration_journal(
            correlation_id=corr_id,
            sequence_number=seq,
            stage=stage,
            component=component,
            run_id=run_id,
            attempt_number=attempt_number if attempt_number is not None else 0,
            outcome=outcome,
            error_code=error_code,
            duration_ms=duration_ms,
        )

    t_start = time.monotonic()
    t0 = time.monotonic()

    run_id = f"sci_{hashlib.sha256(f'{workflow_id}:{task_id}'.encode()).hexdigest()[:14]}"
    spec = SimulationRunSpec(
        name="burgers-1d-mms",
        adapter_name="local-process",
        parameters=(ParameterEntry("command_template_id", "burgers_1d_mms"),),
        expected_outputs=(
            SimulationOutput(
                name="metrics",
                relative_path="burgers_metrics.json",
                artifact_type="numerical-metrics-json",
                required=True,
            ),
            SimulationOutput(
                name="solution",
                relative_path="burgers_solution.npz",
                artifact_type="numerical-solution-npz",
                required=True,
            ),
            SimulationOutput(
                name="manifest",
                relative_path="reproducibility_manifest.json",
                artifact_type="reproducibility-manifest-json",
                required=True,
            ),
        ),
        labels=(("workflow_id", workflow_id), ("task_id", task_id)),
    )

    try:
        run = orchestrator.get_run(run_id)
    except RunNotFoundError:
        run = orchestrator.create_run(spec, run_id=run_id)
        run = orchestrator.validate_run(run.run_id)

    cfg_path = Path(run.workspace_path) / "solver_config.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        json.dumps(burgers_config or {}, indent=2, sort_keys=True),
        encoding="utf-8",
    )

    req = WorkflowSubmissionRequest(
        workflow_id=workflow_id,
        task_id=task_id,
        plugin_id="local-process",
        spec_name="burgers-1d-mms",
        parameters=(("command_template_id", "burgers_1d_mms"),),
        idempotency_key=f"sci_{workflow_id}_{task_id}",
    )
    ewe_ms = round((time.monotonic() - t0) * 1000.0, 3)
    live_ewe = WorkflowEngineIntegration.is_live_ewe_available()
    _record(
        "workflow_accepted_and_validated",
        "ewe" if live_ewe else "ueso.workflow_boundary",
        run.run_id,
        None,
        run.status.value,
        ewe_ms,
    )

    placement: ComputePlacementOutcome | None = None
    reservation: ComputeReservationRecord | None = None
    final_run = run
    art_receipts: tuple[ArtifactExchangeReceipt, ...] = ()
    evve_out: EVVEVerificationOutcome | None = None
    icd_ms = 0.0
    ueso_ms = 0.0
    ueab_ms = 0.0
    evve_ms = 0.0
    captured_exc: BaseException | None = None

    def _execute_body(_inputs: dict[str, Any], _config: dict[str, Any]) -> dict[str, Any]:
        nonlocal placement, reservation, final_run, art_receipts, evve_out
        nonlocal icd_ms, ueso_ms, ueab_ms, evve_ms, captured_exc

        t1 = time.monotonic()
        try:
            placement, active_sched, reservation = disp.reserve_durable(
                orchestrator,
                run.run_id,
                run.current_attempt + 1,
                run.spec.resources,
                scheduler=scheduler,
                cluster_capacity=cluster_capacity,
            )
        except BaseException as exc:
            captured_exc = exc
            raise
        icd_ms = round((time.monotonic() - t1) * 1000.0, 3)
        _record(
            "compute_admission",
            "icd" if placement.live_icd_used else "ueso.placement_double",
            run.run_id,
            None,
            "ADMITTED" if placement.accepted else "REJECTED",
            icd_ms,
            error_code=None if placement.accepted else "COMPUTE_ADMISSION_REJECTED",
        )
        if not placement.accepted:
            err = ComputeAdmissionRejectedError(placement.reason)
            captured_exc = err
            raise err

        t2 = time.monotonic()
        try:
            if run.status == RunStatus.READY:
                final_run = orchestrator.start_run(run.run_id, idempotency_key=req.idempotency_key)
        except BaseException as exc:
            captured_exc = exc
            final_run = orchestrator.get_run(run.run_id)
            raise
        finally:
            if reservation is not None and reservation.state != ReservationState.RELEASED:
                reservation = disp.release_durable(
                    orchestrator, reservation, active_sched, final_run.status
                )
        ueso_ms = round((time.monotonic() - t2) * 1000.0, 3)
        _record(
            "solver_execution_and_release",
            "ueso.local_process",
            final_run.run_id,
            final_run.current_attempt,
            final_run.status.value,
            ueso_ms,
        )

        t3 = time.monotonic()
        try:
            art_receipts = bridge.exchange_run_artifacts(orchestrator, final_run.run_id)
        except BaseException as exc:
            captured_exc = exc
            raise
        ueab_ms = round((time.monotonic() - t3) * 1000.0, 3)
        _record(
            "artifact_exchange",
            "ueab" if all(r.live_ueab_used for r in art_receipts) else "ueso.ueab_double",
            final_run.run_id,
            final_run.current_attempt,
            "VALIDATED",
            ueab_ms,
        )

        npz_path = Path(final_run.workspace_path) / "burgers_solution.npz"
        with np.load(npz_path, allow_pickle=False) as data:
            if "u_numerical" not in data or "u_exact" not in data:
                raise ArtifactError("burgers_solution.npz missing required solution arrays")
            u_num_arr = np.asarray(data["u_numerical"], dtype=np.float64)
            u_ref_arr = np.asarray(data["u_exact"], dtype=np.float64)
            if (
                u_num_arr.ndim != 1
                or u_num_arr.size == 0
                or u_num_arr.shape != u_ref_arr.shape
                or not bool(np.all(np.isfinite(u_num_arr)))
                or not bool(np.all(np.isfinite(u_ref_arr)))
            ):
                raise ArtifactError("burgers_solution.npz contains invalid or non-finite arrays")
            u_num = tuple(float(v) for v in u_num_arr)
            u_exact = tuple(float(v) for v in u_ref_arr)

        t4 = time.monotonic()
        evve_out = evve_int.verify_numeric_output(
            orchestrator,
            final_run.run_id,
            observed_values=u_num,
            reference_values=u_exact,
            relative_tolerance=relative_tolerance,
        )
        evve_ms = round((time.monotonic() - t4) * 1000.0, 3)
        _record(
            "scientific_verification",
            "evve" if evve_out.live_evve_used else "ueso.evve_double",
            final_run.run_id,
            final_run.current_attempt,
            evve_out.evve_verdict,
            evve_ms,
        )
        if require_scientific_acceptance and evve_out.evve_verdict.upper() != "PASS":
            ewe_exc_mod = _try_import("ewe.exceptions")
            if ewe_exc_mod is not None:
                raise ewe_exc_mod.ExecutionError(
                    f"EVVE scientific verification rejected Burgers run {final_run.run_id}"
                )
            raise ValidationError(
                f"EVVE scientific verification rejected Burgers run {final_run.run_id}"
            )
        return {"status": final_run.status.value}

    compiled = wf._compile_ewe_plan(req, handler=_execute_body)
    ewe_plan_id: str | None = None
    ewe_state: str | None = None
    if compiled is not None:
        plan, execute_fn = compiled
        ewe_plan_id = str(plan.plan_id)
        ewe_result = execute_fn(plan)
        ewe_state = str(ewe_result.state.value)
        if captured_exc is not None:
            raise captured_exc
    else:
        _execute_body({}, {})

    assert placement is not None
    assert evve_out is not None
    artifacts = tuple(orchestrator.get_artifacts(final_run.run_id))
    final_receipt = WorkflowSubmissionReceipt(
        workflow_id=workflow_id,
        task_id=task_id,
        run_id=final_run.run_id,
        status=final_run.status,
        artifact_ids=tuple(a.artifact_id for a in artifacts),
        live_ewe_detected=live_ewe,
        ewe_plan_id=ewe_plan_id,
        ewe_state=ewe_state,
    )
    total_ms = round((time.monotonic() - t_start) * 1000.0, 3)
    prov = orchestrator.get_provenance(final_run.run_id)
    consistent = (
        final_receipt.run_id == final_run.run_id == placement.run_id == evve_out.run_id
        and all(a.run_id == final_run.run_id for a in artifacts)
        and all(r.run_id == final_run.run_id for r in art_receipts)
        and len(prov) == 1
        and prov[0].run_id == final_run.run_id
    )
    sci_ok = evve_out.evve_verdict.upper() == "PASS"
    wf_ok = final_run.status == RunStatus.SUCCEEDED and (
        not require_scientific_acceptance or sci_ok
    )
    return EndToEndWorkflowReport(
        workflow_receipt=final_receipt,
        placement_outcome=placement,
        artifacts=artifacts,
        artifact_exchange_receipts=art_receipts,
        evve_outcome=evve_out,
        provenance_count=len(prov),
        all_identifiers_consistent=consistent,
        real_components=(
            "ueso.orchestrator",
            "ueso.solvers.burgers_1d",
            "ewe",
            "icd",
            "ueab",
            "evve",
        ),
        mocked_components=(),
        stage_latencies_ms=(
            ("ewe_precheck_ms", ewe_ms),
            ("icd_admission_ms", icd_ms),
            ("ueso_execution_ms", ueso_ms),
            ("ueab_exchange_ms", ueab_ms),
            ("evve_verify_ms", evve_ms),
            ("total_e2e_ms", total_ms),
        ),
        trace_events=tuple(trace),
        reservation_id=reservation.reservation_id if reservation is not None else None,
        reservation_state=reservation.state.value if reservation is not None else None,
        scientific_accepted=sci_ok,
        workflow_accepted=wf_ok,
    )


def run_scientific_cavity_workflow(
    orchestrator: Orchestrator,
    *,
    workflow_id: str,
    task_id: str,
    cavity_config: dict[str, Any] | None = None,
    divergence_tolerance: float = 1e-6,
    require_steady_convergence: bool = True,
    require_scientific_acceptance: bool = True,
    cluster_capacity: tuple[int, int, int] = (8, 16384, 8),
    scheduler: object | None = None,
) -> EndToEndWorkflowReport:
    """Execute a 5-component workflow running the real 2D cavity solver via local-process."""
    import numpy as np

    wf = WorkflowEngineIntegration(orchestrator)
    disp = ComputeDispatcherIntegration()
    bridge = ArtifactBridgeIntegration()
    evve_int = EVVEIntegration()
    trace: list[IntegrationTraceEvent] = []
    corr_id = f"cav_{workflow_id}_{task_id}_{int(time.time() * 1000)}"

    def _record(
        stage: str,
        component: str,
        run_id: str,
        attempt_number: int | None,
        outcome: str,
        duration_ms: float,
        error_code: str | None = None,
    ) -> None:
        seq = len(trace) + 1
        ev = IntegrationTraceEvent(
            sequence_number=seq,
            stage=stage,
            component=component,
            run_id=run_id,
            attempt_number=attempt_number,
            outcome=outcome,
            duration_ms=duration_ms,
        )
        trace.append(ev)
        orchestrator.store.append_integration_journal(
            correlation_id=corr_id,
            sequence_number=seq,
            stage=stage,
            component=component,
            run_id=run_id,
            attempt_number=attempt_number if attempt_number is not None else 0,
            outcome=outcome,
            error_code=error_code,
            duration_ms=duration_ms,
        )

    t_start = time.monotonic()
    t0 = time.monotonic()

    run_id = f"cav_{hashlib.sha256(f'{workflow_id}:{task_id}'.encode()).hexdigest()[:14]}"
    spec = SimulationRunSpec(
        name="cavity-2d-mac",
        adapter_name="local-process",
        parameters=(ParameterEntry("command_template_id", "cavity_2d_mac"),),
        expected_outputs=(
            SimulationOutput(
                name="config",
                relative_path="cavity_configuration.json",
                artifact_type="cavity-config-json",
                required=True,
            ),
            SimulationOutput(
                name="fields",
                relative_path="cavity_fields.npz",
                artifact_type="cavity-fields-npz",
                required=True,
            ),
            SimulationOutput(
                name="metrics",
                relative_path="cavity_metrics.json",
                artifact_type="cavity-metrics-json",
                required=True,
            ),
            SimulationOutput(
                name="convergence",
                relative_path="cavity_convergence.json",
                artifact_type="cavity-convergence-json",
                required=True,
            ),
            SimulationOutput(
                name="profiles",
                relative_path="cavity_centerline_profiles.json",
                artifact_type="cavity-profiles-json",
                required=True,
            ),
            SimulationOutput(
                name="manifest",
                relative_path="reproducibility_manifest.json",
                artifact_type="reproducibility-manifest-json",
                required=True,
            ),
        ),
        labels=(("workflow_id", workflow_id), ("task_id", task_id)),
    )

    try:
        run = orchestrator.get_run(run_id)
    except RunNotFoundError:
        run = orchestrator.create_run(spec, run_id=run_id)
        run = orchestrator.validate_run(run.run_id)

    cfg_path = Path(run.workspace_path) / "cavity_configuration.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        json.dumps(cavity_config or {}, indent=2, sort_keys=True),
        encoding="utf-8",
    )

    req = WorkflowSubmissionRequest(
        workflow_id=workflow_id,
        task_id=task_id,
        plugin_id="local-process",
        spec_name="cavity-2d-mac",
        parameters=(("command_template_id", "cavity_2d_mac"),),
        idempotency_key=f"cav_{workflow_id}_{task_id}",
    )
    ewe_ms = round((time.monotonic() - t0) * 1000.0, 3)
    live_ewe = WorkflowEngineIntegration.is_live_ewe_available()
    _record(
        "workflow_accepted_and_validated",
        "ewe" if live_ewe else "ueso.workflow_boundary",
        run.run_id,
        None,
        run.status.value,
        ewe_ms,
    )

    placement: ComputePlacementOutcome | None = None
    reservation: ComputeReservationRecord | None = None
    final_run = run
    art_receipts: tuple[ArtifactExchangeReceipt, ...] = ()
    evve_out: EVVEVerificationOutcome | None = None
    steady_ok = False
    icd_ms = 0.0
    ueso_ms = 0.0
    ueab_ms = 0.0
    evve_ms = 0.0
    captured_exc: BaseException | None = None

    def _execute_body(_inputs: dict[str, Any], _config: dict[str, Any]) -> dict[str, Any]:
        nonlocal placement, reservation, final_run, art_receipts, evve_out, steady_ok
        nonlocal icd_ms, ueso_ms, ueab_ms, evve_ms, captured_exc

        t1 = time.monotonic()
        try:
            placement, active_sched, reservation = disp.reserve_durable(
                orchestrator,
                run.run_id,
                run.current_attempt + 1,
                run.spec.resources,
                scheduler=scheduler,
                cluster_capacity=cluster_capacity,
            )
        except BaseException as exc:
            captured_exc = exc
            raise
        icd_ms = round((time.monotonic() - t1) * 1000.0, 3)
        _record(
            "compute_admission",
            "icd" if placement.live_icd_used else "ueso.placement_double",
            run.run_id,
            None,
            "ADMITTED" if placement.accepted else "REJECTED",
            icd_ms,
            error_code=None if placement.accepted else "COMPUTE_ADMISSION_REJECTED",
        )
        if not placement.accepted:
            err = ComputeAdmissionRejectedError(placement.reason)
            captured_exc = err
            raise err

        t2 = time.monotonic()
        try:
            if run.status == RunStatus.READY:
                final_run = orchestrator.start_run(run.run_id, idempotency_key=req.idempotency_key)
        except BaseException as exc:
            captured_exc = exc
            final_run = orchestrator.get_run(run.run_id)
            raise
        finally:
            if reservation is not None and reservation.state != ReservationState.RELEASED:
                reservation = disp.release_durable(
                    orchestrator, reservation, active_sched, final_run.status
                )
        ueso_ms = round((time.monotonic() - t2) * 1000.0, 3)
        _record(
            "solver_execution_and_release",
            "ueso.local_process",
            final_run.run_id,
            final_run.current_attempt,
            final_run.status.value,
            ueso_ms,
        )

        t3 = time.monotonic()
        try:
            art_receipts = bridge.exchange_run_artifacts(orchestrator, final_run.run_id)
        except BaseException as exc:
            captured_exc = exc
            raise
        ueab_ms = round((time.monotonic() - t3) * 1000.0, 3)
        _record(
            "artifact_exchange",
            "ueab" if all(r.live_ueab_used for r in art_receipts) else "ueso.ueab_double",
            final_run.run_id,
            final_run.current_attempt,
            "VALIDATED",
            ueab_ms,
        )

        ws = Path(final_run.workspace_path)
        metrics_data = json.loads((ws / "cavity_metrics.json").read_text(encoding="utf-8"))
        nx_val = int(metrics_data["config"]["nx"])
        ny_val = int(metrics_data["config"]["ny"])
        steady_ok = bool(metrics_data["convergence"]["steady_state_converged"])

        npz_path = ws / "cavity_fields.npz"
        with np.load(npz_path, allow_pickle=False) as data:
            for key in ("u_center", "v_center", "p_center", "divergence"):
                if key not in data:
                    raise ArtifactError(f"cavity_fields.npz missing required array {key!r}")
                arr = np.asarray(data[key], dtype=np.float64)
                if arr.shape != (ny_val, nx_val) or not bool(np.all(np.isfinite(arr))):
                    raise ArtifactError(f"cavity_fields.npz invalid or non-finite array {key!r}")
            div_flat = tuple(float(v) for v in np.asarray(data["divergence"]).ravel())

        t4 = time.monotonic()
        evve_out = evve_int.verify_numeric_output(
            orchestrator,
            final_run.run_id,
            observed_values=div_flat,
            reference_values=tuple(0.0 for _ in div_flat),
            absolute_tolerance=divergence_tolerance,
        )
        evve_ms = round((time.monotonic() - t4) * 1000.0, 3)
        _record(
            "scientific_verification",
            "evve" if evve_out.live_evve_used else "ueso.evve_double",
            final_run.run_id,
            final_run.current_attempt,
            evve_out.evve_verdict,
            evve_ms,
        )
        accepted = evve_out.evve_verdict.upper() == "PASS" and (
            not require_steady_convergence or steady_ok
        )
        if require_scientific_acceptance and not accepted:
            ewe_exc_mod = _try_import("ewe.exceptions")
            if ewe_exc_mod is not None:
                raise ewe_exc_mod.ExecutionError(
                    f"EVVE/steady verification rejected cavity run {final_run.run_id}"
                )
            raise ValidationError(
                f"EVVE/steady verification rejected cavity run {final_run.run_id}"
            )
        return {"status": final_run.status.value}

    compiled = wf._compile_ewe_plan(req, handler=_execute_body)
    ewe_plan_id: str | None = None
    ewe_state: str | None = None
    if compiled is not None:
        plan, execute_fn = compiled
        ewe_plan_id = str(plan.plan_id)
        ewe_result = execute_fn(plan)
        ewe_state = str(ewe_result.state.value)
        if captured_exc is not None:
            raise captured_exc
    else:
        _execute_body({}, {})

    assert placement is not None
    assert evve_out is not None
    artifacts = tuple(orchestrator.get_artifacts(final_run.run_id))
    final_receipt = WorkflowSubmissionReceipt(
        workflow_id=workflow_id,
        task_id=task_id,
        run_id=final_run.run_id,
        status=final_run.status,
        artifact_ids=tuple(a.artifact_id for a in artifacts),
        live_ewe_detected=live_ewe,
        ewe_plan_id=ewe_plan_id,
        ewe_state=ewe_state,
    )
    total_ms = round((time.monotonic() - t_start) * 1000.0, 3)
    prov = orchestrator.get_provenance(final_run.run_id)
    consistent = (
        final_receipt.run_id == final_run.run_id == placement.run_id == evve_out.run_id
        and all(a.run_id == final_run.run_id for a in artifacts)
        and all(r.run_id == final_run.run_id for r in art_receipts)
        and len(prov) == 1
        and prov[0].run_id == final_run.run_id
    )
    sci_ok = evve_out.evve_verdict.upper() == "PASS" and (
        not require_steady_convergence or steady_ok
    )
    wf_ok = final_run.status == RunStatus.SUCCEEDED and (
        not require_scientific_acceptance or sci_ok
    )
    return EndToEndWorkflowReport(
        workflow_receipt=final_receipt,
        placement_outcome=placement,
        artifacts=artifacts,
        artifact_exchange_receipts=art_receipts,
        evve_outcome=evve_out,
        provenance_count=len(prov),
        all_identifiers_consistent=consistent,
        real_components=(
            "ueso.orchestrator",
            "ueso.solvers.cavity_2d",
            "ewe",
            "icd",
            "ueab",
            "evve",
        ),
        mocked_components=(),
        stage_latencies_ms=(
            ("ewe_precheck_ms", ewe_ms),
            ("icd_admission_ms", icd_ms),
            ("ueso_execution_ms", ueso_ms),
            ("ueab_exchange_ms", ueab_ms),
            ("evve_verify_ms", evve_ms),
            ("total_e2e_ms", total_ms),
        ),
        trace_events=tuple(trace),
        reservation_id=reservation.reservation_id if reservation is not None else None,
        reservation_state=reservation.state.value if reservation is not None else None,
        scientific_accepted=sci_ok,
        workflow_accepted=wf_ok,
    )
