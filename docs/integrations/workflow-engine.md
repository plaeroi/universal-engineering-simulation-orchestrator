# Workflow Engine Integration (`ewe 0.5.0`)

- **Contract**: `ueso.interop.workflow` (`1.0.0`) — `WorkflowSubmissionRequest` / `WorkflowSubmissionReceipt`.
- **Status**: **IMPLEMENTED AND TESTED (Live)** in `.venv-ecosystem` against real `ewe 0.5.0` (`WorkflowDefinition`, `compile_execution_plan`, `execute_plan`); falls back cleanly to boundary adapter mode in zero-dependency `.venv-verify`.
- **Idempotency**: Deterministic `run_id = wf_<sha256(workflow_id:task_id)[:14]>`, spec-digest conflict rejection, and `idempotency_key` forwarding to `Orchestrator.start_run`.
