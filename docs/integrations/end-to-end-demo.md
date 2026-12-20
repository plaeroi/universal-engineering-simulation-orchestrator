# End-to-End Engineering Workflow Demo

`ueso.integrations.run_end_to_end_integration()` executes:
1. `WorkflowEngineIntegration.submit_and_run()` using `org.ueso.reference-mock` (deterministic test fixture).
2. `ComputeDispatcherIntegration.request_placement()` (live `icd.contracts.ResourceRequest` or `PlacementProviderProtocol`).
3. `ArtifactBridgeIntegration.exchange_run_artifacts()` (live `ueab.contracts.Checksum` + SHA-256 verification).
4. `EVVEIntegration.verify_numeric_output()` (live `evve.core.engine.verify_case`).
5. Verifies consistent `run_id` across workflow receipt, placement, artifacts, provenance, and EVVE outcome, and explicitly lists `real_components` vs `mocked_components` in `EndToEndWorkflowReport`.
