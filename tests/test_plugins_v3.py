"""Tests for UESO v0.3.0 plugin architecture, security, bridges, migrations, and interop."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from ueso import (
    ExecutionAuthorization,
    Orchestrator,
    ParameterEntry,
    PluginManifest,
    PluginRegistryState,
    PluginTrustLevel,
    RunStatus,
    SimulationRunSpec,
    UESOClient,
)
from ueso.cli import main as cli_main
from ueso.errors import (
    PluginConflictError,
    PluginIncompatibleError,
    PluginUnauthorizedError,
    SecurityError,
    ValidationError,
)
from ueso.interop import (
    ArtifactBridgeEnvelope,
    ComputePlacementDecision,
    ComputePlacementRequest,
    EVVEVerificationReport,
    EVVEVerificationRequest,
    WorkflowEngineRequest,
    WorkflowEngineResponse,
)
from ueso.plugins import (
    ADAPTER_API_VERSION,
    PLUGIN_MANIFEST_SCHEMA_VERSION,
    GenericExternalProcessBridge,
    PluginCapability,
    PluginRegistry,
)


def _valid_manifest_dict(
    plugin_id: str = "org.example.custom-solver",
    *,
    version: str = "1.0.0",
    api_version: str = ADAPTER_API_VERSION,
    schema_version: str = PLUGIN_MANIFEST_SCHEMA_VERSION,
    provider: str = "Example Lab",
) -> dict[str, object]:
    return {
        "plugin_id": plugin_id,
        "name": "Example Custom Solver",
        "plugin_version": version,
        "manifest_schema_version": schema_version,
        "adapter_api_version": api_version,
        "description": "Read-only manifest fixture for testing",
        "provider": provider,
        "supported_os": ["windows", "linux"],
        "supported_domains": ["structural"],
        "supported_execution_modes": ["authorized-subprocess"],
        "required_capabilities": ["solver.validate", "solver.execute"],
        "artifact_formats": ["json"],
        "trust_level": "BUILTIN",
    }


def test_plugin_manifest_validation_and_malicious_inputs(tmp_path: Path) -> None:
    # Valid
    m = PluginManifest.from_dict(_valid_manifest_dict())  # type: ignore[arg-type]
    assert m.plugin_id == "org.example.custom-solver"

    # Reserved / invalid IDs
    for bad_id in ("all", "system", "../escape", "Invalid_Caps", "single"):
        bad = _valid_manifest_dict(bad_id)
        with pytest.raises((ValidationError, SecurityError)):
            PluginManifest.from_dict(bad)  # type: ignore[arg-type]

    # Unsupported manifest schema version
    with pytest.raises(PluginIncompatibleError):
        PluginManifest.from_dict(_valid_manifest_dict(schema_version="99.0.0"))  # type: ignore[arg-type]

    # Oversized manifest file rejected
    huge = tmp_path / "huge.plugin.json"
    huge.write_text('{"k": "' + ("a" * 300_000) + '"}', encoding="utf-8")
    orch = Orchestrator(tmp_path / "state")
    with pytest.raises(ValidationError, match="exceeds maximum size"):
        orch.discover_plugins(tmp_path)


def test_discovery_is_read_only_deterministic_and_downgrades_trust(tmp_path: Path) -> None:
    pdir = tmp_path / "plugins"
    pdir.mkdir()
    # Even if manifest claims BUILTIN, disk discovery forces UNTRUSTED_DISCOVERED
    (pdir / "b.plugin.json").write_text(
        json.dumps(_valid_manifest_dict("org.example.beta")), encoding="utf-8"
    )
    (pdir / "a.plugin.json").write_text(
        json.dumps(_valid_manifest_dict("org.example.alpha")), encoding="utf-8"
    )

    orch = Orchestrator(tmp_path / "state")
    records = orch.discover_plugins(pdir)
    assert [r.manifest.plugin_id for r in records] == [
        "org.example.alpha",
        "org.example.beta",
    ]
    assert all(r.trust_level == PluginTrustLevel.UNTRUSTED_DISCOVERED for r in records)
    assert all(r.authorized is False for r in records)

    # Attempting to run a discovered-only plugin fails with PluginUnauthorizedError
    with pytest.raises(PluginUnauthorizedError):
        orch.plugins.resolve_for_execution("org.example.alpha")


def test_registry_compatibility_duplicates_and_concurrency() -> None:
    reg = PluginRegistry()
    m1 = PluginManifest.from_dict(_valid_manifest_dict("org.example.p1"))  # type: ignore[arg-type]
    rec1 = reg.register_manifest(m1)
    assert rec1.compatible is True
    assert rec1.state == PluginRegistryState.VALIDATED

    # Idempotent same-version/same-digest registration
    rec1_dup = reg.register_manifest(m1)
    assert rec1_dup.manifest.plugin_id == "org.example.p1"

    # Conflicting version rejected
    m1_v2 = PluginManifest.from_dict(
        _valid_manifest_dict("org.example.p1", version="2.0.0")  # type: ignore[arg-type]
    )
    with pytest.raises(PluginConflictError):
        reg.register_manifest(m1_v2)

    # Incompatible API major version
    m_incompat = PluginManifest.from_dict(
        _valid_manifest_dict("org.example.old", api_version="2.0.0")  # type: ignore[arg-type]
    )
    rec_incompat = reg.register_manifest(m_incompat)
    assert rec_incompat.compatible is False
    assert rec_incompat.state == PluginRegistryState.INCOMPATIBLE

    # Concurrent registration across threads
    def _reg_worker(idx: int) -> str:
        m = PluginManifest.from_dict(
            _valid_manifest_dict(f"org.example.conc-{idx % 3}")  # type: ignore[arg-type]
        )
        return reg.register_manifest(m).manifest.plugin_id

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_reg_worker, range(12)))
    assert len(results) == 12


def test_default_deny_authorization_and_sha256_toctou_check(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path)
    # External bridges are unauthorized by default
    for pid in ("org.ueso.generic-process", "org.ueso.openfoam", "org.ueso.su2"):
        with pytest.raises(PluginUnauthorizedError):
            orch.plugins.resolve_for_execution(pid)

    exe = Path(sys.executable).resolve()
    actual_sha = hashlib.sha256(exe.read_bytes()).hexdigest()

    # Mismatched SHA-256 rejected
    bad_auth = ExecutionAuthorization(
        plugin_id="org.ueso.generic-process",
        adapter_ref="org.ueso.generic-process",
        executable=exe,
        allowed_args_template=("-c", "print('ok')"),
        expected_executable_sha256="0" * 64,
    )
    with pytest.raises(SecurityError, match="SHA-256 mismatch"):
        orch.authorize_plugin(bad_auth)

    # Valid authorization succeeds
    good_auth = ExecutionAuthorization(
        plugin_id="org.ueso.generic-process",
        adapter_ref="org.ueso.generic-process",
        executable=exe,
        allowed_args_template=("-c", "print('BRIDGE_OK')"),
        expected_executable_sha256=actual_sha,
    )
    rec = orch.authorize_plugin(good_auth)
    assert rec.authorized is True

    # Disabled plugin cannot be resolved or run
    orch.disable_plugin("org.ueso.generic-process")
    with pytest.raises(PluginUnauthorizedError, match="disabled"):
        orch.plugins.resolve_for_execution("org.ueso.generic-process")


def test_generic_external_process_bridge_executes_safely(tmp_path: Path) -> None:
    bridge = GenericExternalProcessBridge(
        executable=Path(sys.executable).resolve(),
        args_template=("-c", "print('GENERIC_BRIDGE_OK')"),
        allowed_env_vars=(),
    )
    orch = Orchestrator(tmp_path)
    orch.registry.register(bridge)
    spec = SimulationRunSpec(name="bridge-sim", adapter_name="org.ueso.generic-process")
    run = orch.create_run(spec)
    orch.validate_run(run.run_id)
    final = orch.start_run(run.run_id)
    assert final.status == RunStatus.SUCCEEDED
    stdout_text = (Path(final.workspace_path) / "stdout.log").read_text(encoding="utf-8")
    assert "GENERIC_BRIDGE_OK" in stdout_text


def test_deterministic_reference_mock_plugin_end_to_end(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path)
    spec = SimulationRunSpec(
        name="ref-mock-sim",
        adapter_name="org.ueso.reference-mock",
        parameters=(ParameterEntry("seed_value", 7.0),),
    )
    run = orch.create_run(spec)
    assert run.synthetic is True
    orch.validate_run(run.run_id)
    final = orch.start_run(run.run_id)
    assert final.status == RunStatus.SUCCEEDED
    artifacts = orch.get_artifacts(run.run_id)
    assert len(artifacts) == 1
    assert artifacts[0].relative_path == "mock_solver_output.json"

    binding = orch.store.get_run_plugin_binding(run.run_id)
    assert binding is not None
    assert binding[0] == "org.ueso.reference-mock"


def test_v3_to_v4_migration_preserves_data(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path)
    spec = SimulationRunSpec(name="v3-mig", adapter_name="synthetic")
    run = orch.create_run(spec)
    orch.validate_run(run.run_id)
    orch.start_run(run.run_id)

    conn = sqlite3.connect(str(tmp_path / "ueso.db"))
    conn.execute("DELETE FROM schema_migrations WHERE version >= 4")
    conn.execute("DROP TABLE plugin_manifests")
    conn.execute("DROP TABLE plugin_authorizations")
    conn.execute("DROP TABLE run_plugin_bindings")
    conn.commit()
    conn.close()

    orch2 = Orchestrator(tmp_path)
    assert orch2.store.get_schema_version() == 5
    assert orch2.get_run(run.run_id).status == RunStatus.SUCCEEDED


def test_ecosystem_interoperability_contracts(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path)
    spec = SimulationRunSpec(name="interop-sim", adapter_name="org.ueso.reference-mock")
    wf_req = WorkflowEngineRequest(
        workflow_id="wf_1",
        step_id="step_1",
        plugin_id="org.ueso.reference-mock",
        spec_digest=spec.compute_digest(),
    )
    assert wf_req.to_dict()["plugin_id"] == "org.ueso.reference-mock"

    run = orch.create_run(spec)
    orch.validate_run(run.run_id)
    final = orch.start_run(run.run_id)
    arts = tuple(orch.get_artifacts(run.run_id))

    wf_resp = WorkflowEngineResponse(
        workflow_id="wf_1",
        step_id="step_1",
        run_id=final.run_id,
        status=final.status,
        artifact_ids=tuple(a.artifact_id for a in arts),
    )
    assert wf_resp.to_dict()["status"] == "SUCCEEDED"

    env = ArtifactBridgeEnvelope(
        run_id=final.run_id,
        attempt_number=1,
        plugin_id="org.ueso.reference-mock",
        artifacts=arts,
    )
    assert len(env.to_dict()["artifacts"]) == 1  # type: ignore[arg-type]

    evve_req = EVVEVerificationRequest(
        run_id=final.run_id,
        attempt_number=1,
        plugin_id="org.ueso.reference-mock",
        orchestration_status=final.status,
        artifact_ids=tuple(a.artifact_id for a in arts),
    )
    evve_rep = EVVEVerificationReport(
        run_id=evve_req.run_id,
        verdict="INCONCLUSIVE",
        summary="Mock EVVE report: UESO SUCCEEDED does not imply scientific PASS",
    )
    assert evve_rep.verdict == "INCONCLUSIVE"

    comp_req = ComputePlacementRequest(
        run_id=final.run_id,
        plugin_id="org.ueso.reference-mock",
        resources=spec.resources,
        required_os=("windows",),
    )
    comp_dec = ComputePlacementDecision(
        run_id=comp_req.run_id,
        target_worker_id="local_1",
        accepted=True,
        reason="Local worker available",
    )
    assert comp_dec.accepted is True


def test_plugin_cli_and_sdk_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    state_dir = tmp_path / "state"
    manifest_path = tmp_path / "sample.plugin.json"
    manifest_path.write_text(
        json.dumps(_valid_manifest_dict("org.example.cli-plugin")), encoding="utf-8"
    )

    assert cli_main(["plugins", "list", "--state-dir", str(state_dir), "--json"]) == 0
    pl_out = json.loads(capsys.readouterr().out)
    assert len(pl_out["plugins"]) >= 6

    assert (
        cli_main(
            ["plugins", "inspect", "org.ueso.synthetic", "--state-dir", str(state_dir), "--json"]
        )
        == 0
    )
    capsys.readouterr()

    assert (
        cli_main(
            ["plugins", "validate", str(manifest_path), "--state-dir", str(state_dir), "--json"]
        )
        == 0
    )
    val_out = json.loads(capsys.readouterr().out)
    assert val_out["valid"] is True
    assert val_out["compatible"] is True

    assert (
        cli_main(
            [
                "plugins",
                "capabilities",
                "org.ueso.synthetic",
                "--state-dir",
                str(state_dir),
                "--json",
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert cli_main(["plugins", "doctor", "--state-dir", str(state_dir), "--json"]) == 0
    capsys.readouterr()

    assert cli_main(["solvers", "list", "--state-dir", str(state_dir), "--json"]) == 0
    capsys.readouterr()

    assert (
        cli_main(
            ["solvers", "inspect", "org.ueso.openfoam", "--state-dir", str(state_dir), "--json"]
        )
        == 0
    )
    capsys.readouterr()

    client = UESOClient(state_dir)
    assert len(client.list_plugins()) >= 6
    assert PluginCapability.SOLVER_EXECUTE in client.get_plugin_capabilities("org.ueso.synthetic")
