"""Tests for artifact integrity, security rejections, local process adapter, and CLI."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ueso import (
    Orchestrator,
    ParameterEntry,
    RunStatus,
    SimulationRunSpec,
)
from ueso.adapters import (
    AdapterRegistry,
    AllowedCommandTemplate,
    DeterministicSyntheticAdapter,
    RestrictedLocalProcessAdapter,
)
from ueso.artifacts import collect_artifact
from ueso.cli import main as cli_main
from ueso.errors import ArtifactError, SecurityError


def test_artifact_integrity_and_oversized_rejection(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    good = ws / "output.txt"
    good.write_text("hello ueso", encoding="utf-8")

    manifest = collect_artifact(
        workspace_dir=ws,
        relative_path="output.txt",
        run_id="run_1",
        attempt_number=1,
        adapter_name="synthetic",
        artifact_type="text",
        synthetic=True,
    )
    assert manifest.size_bytes == 10
    assert len(manifest.sha256) == 64

    with pytest.raises(ArtifactError, match="exceeds max size"):
        collect_artifact(
            workspace_dir=ws,
            relative_path="output.txt",
            run_id="run_1",
            attempt_number=1,
            adapter_name="synthetic",
            artifact_type="text",
            synthetic=True,
            max_bytes=5,
        )

    with pytest.raises(ArtifactError, match="missing"):
        collect_artifact(
            workspace_dir=ws,
            relative_path="does_not_exist.txt",
            run_id="run_1",
            attempt_number=1,
            adapter_name="synthetic",
            artifact_type="text",
            synthetic=True,
        )


def test_artifact_path_traversal_rejected_in_orchestrator(tmp_path: Path) -> None:
    orch = Orchestrator(tmp_path)
    spec = SimulationRunSpec(
        name="traversal-test",
        adapter_name="synthetic",
        parameters=(ParameterEntry("mode", "invalid_path_traversal"),),
    )
    run = orch.create_run(spec)
    orch.validate_run(run.run_id)
    final = orch.start_run(run.run_id)
    assert final.status == RunStatus.FAILED
    assert final.last_error is not None
    assert final.last_error.code == "SECURITY_ERROR"


def test_symlink_escape_rejected(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("top-secret", encoding="utf-8")
    link_path = ws / "escape_link.txt"

    try:
        os.symlink(outside, link_path)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Symlink creation requires elevated privileges on this Windows host: {exc}")

    with pytest.raises(SecurityError, match="Symlink"):
        collect_artifact(
            workspace_dir=ws,
            relative_path="escape_link.txt",
            run_id="run_1",
            attempt_number=1,
            adapter_name="synthetic",
            artifact_type="text",
            synthetic=True,
        )


def test_symlink_escape_rejected_via_stat_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    target = ws / "fake_link.txt"
    target.write_text("data", encoding="utf-8")

    orig_is_symlink = Path.is_symlink

    def _fake_is_symlink(self: Path) -> bool:
        if self.name == "fake_link.txt":
            return True
        return orig_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", _fake_is_symlink)

    with pytest.raises(SecurityError, match="Symlink"):
        collect_artifact(
            workspace_dir=ws,
            relative_path="fake_link.txt",
            run_id="run_1",
            attempt_number=1,
            adapter_name="synthetic",
            artifact_type="text",
            synthetic=True,
        )


def test_restricted_local_process_adapter_allowlist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UESO_TEST_SECRET", "super-secret-value")
    tpl = AllowedCommandTemplate(
        template_id="python_echo",
        executable=Path(sys.executable),
        fixed_args=(
            "-c",
            (
                "import os, sys; print('HELLO_LOCAL'); "
                "print('SECRET=' + os.environ.get('UESO_TEST_SECRET', 'NONE'))"
            ),
        ),
        allowed_env_vars=(),
    )
    registry = AdapterRegistry(include_defaults=False)
    registry.register(DeterministicSyntheticAdapter())
    registry.register(RestrictedLocalProcessAdapter(allowed_templates=(tpl,)))

    orch = Orchestrator(tmp_path, registry=registry)
    spec = SimulationRunSpec(
        name="local-proc-sim",
        adapter_name="local-process",
        parameters=(ParameterEntry("command_template_id", "python_echo"),),
    )
    run = orch.create_run(spec)
    orch.validate_run(run.run_id)
    final = orch.start_run(run.run_id)
    assert final.status == RunStatus.SUCCEEDED
    assert final.synthetic is False

    stdout_text = (Path(final.workspace_path) / "stdout.log").read_text(encoding="utf-8")
    assert "HELLO_LOCAL" in stdout_text
    assert "SECRET=NONE" in stdout_text
    assert "super-secret-value" not in stdout_text


def test_cli_end_to_end_and_error_handling(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state_dir = tmp_path / "state"
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(
        json.dumps(
            {
                "schema_version": "1.0.0",
                "name": "cli-sim",
                "adapter_name": "synthetic",
                "parameters": [{"key": "mode", "value": "success"}],
            }
        ),
        encoding="utf-8",
    )

    assert cli_main(["--state-dir", str(state_dir), "--json", "doctor"]) == 0
    doc_out = json.loads(capsys.readouterr().out)
    assert doc_out["status"] == "ok"

    assert cli_main(["--state-dir", str(state_dir), "--json", "adapters", "list"]) == 0
    adapters_out = json.loads(capsys.readouterr().out)
    assert len(adapters_out["adapters"]) >= 2

    assert (
        cli_main(
            [
                "--state-dir",
                str(state_dir),
                "--json",
                "runs",
                "create",
                str(spec_path),
                "--run-id",
                "cli_run_1",
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert cli_main(["--state-dir", str(state_dir), "--json", "runs", "validate", "cli_run_1"]) == 0
    capsys.readouterr()

    assert cli_main(["--state-dir", str(state_dir), "--json", "runs", "start", "cli_run_1"]) == 0
    start_out = json.loads(capsys.readouterr().out)
    assert start_out["status"] == "SUCCEEDED"

    assert cli_main(["--state-dir", str(state_dir), "--json", "runs", "events", "cli_run_1"]) == 0
    events_out = json.loads(capsys.readouterr().out)
    assert len(events_out["events"]) == 7

    assert (
        cli_main(["--state-dir", str(state_dir), "--json", "runs", "artifacts", "cli_run_1"]) == 0
    )
    art_out = json.loads(capsys.readouterr().out)
    assert len(art_out["artifacts"]) == 2

    # Missing run -> non-zero exit
    assert cli_main(["--state-dir", str(state_dir), "--json", "runs", "status", "missing_id"]) == 1
    capsys.readouterr()

    # Duplicate-key JSON -> non-zero exit
    bad_json = tmp_path / "dup.json"
    bad_json.write_text('{"name": "a", "name": "b", "adapter_name": "synthetic"}', encoding="utf-8")
    assert cli_main(["--state-dir", str(state_dir), "--json", "runs", "create", str(bad_json)]) == 1
    capsys.readouterr()

    # --version flag
    proc = subprocess.run(
        [sys.executable, "-m", "ueso.cli", "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "ueso 0.3.7" in proc.stdout
