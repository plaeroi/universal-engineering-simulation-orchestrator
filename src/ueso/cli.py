"""Standard-library argparse CLI for UESO v0.2.0."""

from __future__ import annotations

import argparse
import json
import platform
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from ueso.contracts import RunStatus, SimulationRunSpec
from ueso.errors import UESOError
from ueso.orchestrator import UESO_VERSION, Orchestrator
from ueso.plugins.contracts import negotiate_api_compatibility
from ueso.plugins.discovery import load_plugin_manifest_file
from ueso.security import JsonValue, load_strict_json_file

if TYPE_CHECKING:
    from collections.abc import Sequence


def _emit(payload: object, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    elif isinstance(payload, str):
        print(payload)
    else:
        print(json.dumps(payload, indent=2, sort_keys=True))


def _build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--state-dir",
        type=Path,
        default=argparse.SUPPRESS,
        help="Local state directory for SQLite DB and run workspaces (default: .ueso)",
    )
    common.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Emit machine-readable JSON output",
    )

    parser = argparse.ArgumentParser(
        prog="ueso",
        description="Universal Engineering Simulation Orchestrator (UESO) CLI",
        parents=[common],
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"ueso {UESO_VERSION}",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    # ueso doctor
    p_doc = subparsers.add_parser(
        "doctor",
        parents=[common],
        help="Check UESO local environment and persistence health",
    )
    p_doc.add_argument(
        "--concurrency",
        action="store_true",
        help="Include SQLite WAL, schema version, and lease concurrency diagnostics",
    )

    # ueso adapters list
    adapters_parser = subparsers.add_parser(
        "adapters",
        parents=[common],
        help="Inspect registered solver adapters",
    )
    adapters_sub = adapters_parser.add_subparsers(dest="adapters_command", required=True)
    adapters_sub.add_parser("list", parents=[common], help="List available solver adapters")

    # ueso workers ...
    workers_parser = subparsers.add_parser(
        "workers",
        parents=[common],
        help="Inspect registered worker sessions",
    )
    workers_sub = workers_parser.add_subparsers(dest="workers_command", required=True)
    workers_sub.add_parser("list", parents=[common], help="List all worker sessions")
    workers_sub.add_parser("status", parents=[common], help="Show active worker summary")

    # ueso plugins ...
    plugins_parser = subparsers.add_parser(
        "plugins",
        parents=[common],
        help="Inspect and validate simulation plugins",
    )
    plugins_sub = plugins_parser.add_subparsers(dest="plugins_command", required=True)
    p_pl_list = plugins_sub.add_parser("list", parents=[common], help="List registered plugins")
    p_pl_list.add_argument(
        "--plugin-dir", type=Path, default=None, help="Optional manifest directory to scan"
    )
    p_pl_insp = plugins_sub.add_parser(
        "inspect", parents=[common], help="Inspect a registered plugin"
    )
    p_pl_insp.add_argument("plugin_id", help="Plugin identifier")
    p_pl_val = plugins_sub.add_parser(
        "validate", parents=[common], help="Validate a plugin manifest JSON file"
    )
    p_pl_val.add_argument("manifest_path", type=Path, help="Path to plugin manifest JSON")
    p_pl_cap = plugins_sub.add_parser(
        "capabilities", parents=[common], help="Show declared capabilities for a plugin"
    )
    p_pl_cap.add_argument("plugin_id", help="Plugin identifier")
    plugins_sub.add_parser("doctor", parents=[common], help="Run health checks on all plugins")

    # ueso solvers ...
    solvers_parser = subparsers.add_parser(
        "solvers",
        parents=[common],
        help="Inspect registered solver plugins",
    )
    solvers_sub = solvers_parser.add_subparsers(dest="solvers_command", required=True)
    solvers_sub.add_parser("list", parents=[common], help="List solver plugins")
    p_sol_insp = solvers_sub.add_parser("inspect", parents=[common], help="Inspect a solver plugin")
    p_sol_insp.add_argument("solver_id", help="Solver plugin identifier")

    # ueso runs ...
    runs_parser = subparsers.add_parser(
        "runs",
        parents=[common],
        help="Manage simulation runs",
    )
    runs_sub = runs_parser.add_subparsers(dest="runs_command", required=True)

    p_create = runs_sub.add_parser(
        "create", parents=[common], help="Create a run from a JSON specification"
    )
    p_create.add_argument("spec_path", type=Path, help="Path to SimulationRunSpec JSON file")
    p_create.add_argument("--run-id", default=None, help="Optional explicit run ID")

    p_validate = runs_sub.add_parser("validate", parents=[common], help="Validate a created run")
    p_validate.add_argument("run_id", help="Run identifier")

    p_start = runs_sub.add_parser("start", parents=[common], help="Start a validated run")
    p_start.add_argument("run_id", help="Run identifier")
    p_start.add_argument("--idempotency-key", default=None, help="Optional idempotency key")

    p_status = runs_sub.add_parser("status", parents=[common], help="Show run status")
    p_status.add_argument("run_id", help="Run identifier")

    p_list = runs_sub.add_parser("list", parents=[common], help="List runs")
    p_list.add_argument("--status", default=None, help="Filter by RunStatus")
    p_list.add_argument("--limit", type=int, default=50, help="Maximum runs to return")

    p_cancel = runs_sub.add_parser("cancel", parents=[common], help="Request run cancellation")
    p_cancel.add_argument("run_id", help="Run identifier")
    p_cancel.add_argument("--reason", default="Cancelled via CLI", help="Cancellation reason")
    p_cancel.add_argument("--idempotency-key", default=None, help="Optional idempotency key")

    p_events = runs_sub.add_parser(
        "events", parents=[common], help="List lifecycle events for a run"
    )
    p_events.add_argument("run_id", help="Run identifier")

    p_artifacts = runs_sub.add_parser(
        "artifacts", parents=[common], help="List artifact manifests for a run"
    )
    p_artifacts.add_argument("run_id", help="Run identifier")

    p_retry = runs_sub.add_parser(
        "retry", parents=[common], help="Retry a failed, timed-out, or interrupted run"
    )
    p_retry.add_argument("run_id", help="Run identifier")
    p_retry.add_argument("--idempotency-key", default=None, help="Optional idempotency key")

    p_ownership = runs_sub.add_parser(
        "ownership", parents=[common], help="Show current lease and fencing ownership for a run"
    )
    p_ownership.add_argument("run_id", help="Run identifier")

    p_reconcile = runs_sub.add_parser(
        "reconcile", parents=[common], help="Inspect and reconcile run ownership/process state"
    )
    p_reconcile.add_argument("run_id", help="Run identifier")
    p_reconcile.add_argument(
        "--resolve-ambiguous",
        action="store_true",
        help="Clear manual reconciliation flag if process is verified missing",
    )

    p_recovery = runs_sub.add_parser(
        "recovery", parents=[common], help="Show persisted recovery decisions for a run"
    )
    p_recovery.add_argument("run_id", help="Run identifier")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    as_json: bool = bool(getattr(args, "json", False))
    state_dir: Path = getattr(args, "state_dir", Path(".ueso"))

    try:
        orch = Orchestrator(state_dir)

        if args.command == "doctor":
            adapters = orch.list_adapters()
            report: dict[str, JsonValue] = {
                "ueso_version": UESO_VERSION,
                "python_version": platform.python_version(),
                "platform": platform.platform(),
                "state_dir": str(orch.base_dir),
                "db_exists": orch.db_path.exists(),
                "schema_version": orch.store.get_schema_version(),
                "adapters_total": len(adapters),
                "adapters_available": sum(1 for a in adapters if a.is_available),
                "status": "ok",
            }
            if getattr(args, "concurrency", False):
                sessions = orch.list_worker_sessions(active_only=True)
                report["concurrency"] = {
                    "model": "multi-process-sqlite-leases",
                    "sqlite_journal_mode": "WAL",
                    "sqlite_synchronous": "FULL",
                    "active_worker_sessions": len(sessions),
                    "lease_duration_seconds": orch.lease_policy.lease_duration_seconds,
                    "heartbeat_interval_seconds": orch.lease_policy.heartbeat_interval_seconds,
                }
            _emit(report, as_json=as_json)
            return 0

        if args.command == "adapters" and args.adapters_command == "list":
            descriptors = [d.to_dict() for d in orch.list_adapters()]
            _emit({"adapters": descriptors}, as_json=as_json)
            return 0

        if args.command == "workers":
            if args.workers_command == "list":
                worker_list = [s.to_dict() for s in orch.list_worker_sessions()]
                _emit({"workers": worker_list}, as_json=as_json)
                return 0
            if args.workers_command == "status":
                active_sessions = orch.list_worker_sessions(active_only=True)
                all_sess = orch.list_worker_sessions(active_only=False)
                _emit(
                    {
                        "active_workers": len(active_sessions),
                        "total_sessions": len(all_sess),
                        "sessions": [s.to_dict() for s in active_sessions],
                    },
                    as_json=as_json,
                )
                return 0

        if args.command == "plugins":
            if args.plugins_command == "list":
                if args.plugin_dir is not None:
                    orch.discover_plugins(args.plugin_dir)
                records = [r.to_dict() for r in orch.list_plugins()]
                _emit({"plugins": records}, as_json=as_json)
                return 0
            if args.plugins_command == "inspect":
                rec = orch.inspect_plugin(args.plugin_id)
                _emit(rec.to_dict(), as_json=as_json)
                return 0
            if args.plugins_command == "validate":
                manifest = load_plugin_manifest_file(args.manifest_path)
                compat, reason = negotiate_api_compatibility(manifest.adapter_api_version)
                _emit(
                    {
                        "valid": True,
                        "compatible": compat,
                        "compatibility_reason": reason,
                        "manifest": manifest.to_dict(),
                    },
                    as_json=as_json,
                )
                return 0 if compat else 1
            if args.plugins_command == "capabilities":
                rec = orch.inspect_plugin(args.plugin_id)
                _emit(
                    {
                        "plugin_id": args.plugin_id,
                        "required_capabilities": [
                            c.value for c in rec.manifest.required_capabilities
                        ],
                        "optional_capabilities": [
                            c.value for c in rec.manifest.optional_capabilities
                        ],
                    },
                    as_json=as_json,
                )
                return 0
            if args.plugins_command == "doctor":
                checks = [
                    orch.plugin_health(r.manifest.plugin_id).to_dict() for r in orch.list_plugins()
                ]
                _emit({"plugin_health": checks}, as_json=as_json)
                return 0

        if args.command == "solvers":
            if args.solvers_command == "list":
                solvers = [r.to_dict() for r in orch.list_solvers()]
                _emit({"solvers": solvers}, as_json=as_json)
                return 0
            if args.solvers_command == "inspect":
                rec = orch.inspect_plugin(args.solver_id)
                _emit(rec.to_dict(), as_json=as_json)
                return 0

        if args.command == "runs":
            if args.runs_command == "create":
                raw = load_strict_json_file(args.spec_path)
                spec = SimulationRunSpec.from_dict(raw)
                run = orch.create_run(spec, run_id=args.run_id)
                _emit(run.to_dict(), as_json=as_json)
                return 0

            if args.runs_command == "validate":
                run = orch.validate_run(args.run_id)
                _emit(run.to_dict(), as_json=as_json)
                return 0 if run.status == RunStatus.READY else 1

            if args.runs_command == "start":
                run = orch.start_run(args.run_id, idempotency_key=args.idempotency_key)
                _emit(run.to_dict(), as_json=as_json)
                return 0 if run.status == RunStatus.SUCCEEDED else 1

            if args.runs_command == "status":
                run = orch.get_run(args.run_id)
                _emit(run.to_dict(), as_json=as_json)
                return 0

            if args.runs_command == "list":
                status_filter = RunStatus(args.status) if args.status is not None else None
                runs = [r.to_dict() for r in orch.list_runs(status=status_filter, limit=args.limit)]
                _emit({"runs": runs}, as_json=as_json)
                return 0

            if args.runs_command == "cancel":
                req = orch.cancel_run(
                    args.run_id,
                    reason=args.reason,
                    idempotency_key=args.idempotency_key,
                )
                _emit(req.to_dict(), as_json=as_json)
                return 0

            if args.runs_command == "events":
                events = [e.to_dict() for e in orch.get_run_events(args.run_id)]
                _emit({"events": events}, as_json=as_json)
                return 0

            if args.runs_command == "artifacts":
                artifacts = [a.to_dict() for a in orch.get_artifacts(args.run_id)]
                _emit({"artifacts": artifacts}, as_json=as_json)
                return 0

            if args.runs_command == "retry":
                run = orch.retry_run(args.run_id, idempotency_key=args.idempotency_key)
                _emit(run.to_dict(), as_json=as_json)
                return 0 if run.status == RunStatus.SUCCEEDED else 1

            if args.runs_command == "ownership":
                lease = orch.get_run_ownership(args.run_id)
                _emit(
                    {"run_id": args.run_id, "lease": lease.to_dict() if lease else None},
                    as_json=as_json,
                )
                return 0

            if args.runs_command == "reconcile":
                decision = orch.reconcile_run(
                    args.run_id,
                    resolve_ambiguous=bool(args.resolve_ambiguous),
                )
                _emit(decision.to_dict(), as_json=as_json)
                return 0

            if args.runs_command == "recovery":
                decisions = [d.to_dict() for d in orch.get_recovery_evidence(args.run_id)]
                _emit({"run_id": args.run_id, "recovery_decisions": decisions}, as_json=as_json)
                return 0

        parser.error("Unknown command")
        return 2

    except (UESOError, ValueError) as exc:
        err_payload = {
            "error": type(exc).__name__,
            "code": getattr(exc, "code", "CLI_ERROR"),
            "message": str(exc),
        }
        if as_json:
            print(json.dumps(err_payload, indent=2, sort_keys=True), file=sys.stderr)
        else:
            print(f"Error [{err_payload['code']}]: {err_payload['message']}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
