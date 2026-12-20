"""Tests for lifecycle state machine, contracts, and strict JSON/security controls."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from ueso.contracts import (
    ParameterEntry,
    RetryPolicy,
    RunStatus,
    SimulationRunSpec,
    TimeoutPolicy,
)
from ueso.errors import LifecycleTransitionError, SecurityError, ValidationError
from ueso.lifecycle import LEGAL_TRANSITIONS, assert_valid_transition, is_valid_transition
from ueso.security import (
    MAX_JSON_BYTES,
    load_strict_json_file,
    parse_strict_json,
    resolve_safe_relative_path,
)

if TYPE_CHECKING:
    from pathlib import Path


def test_valid_lifecycle_transitions() -> None:
    expected_pairs = [
        (RunStatus.CREATED, RunStatus.VALIDATING),
        (RunStatus.VALIDATING, RunStatus.READY),
        (RunStatus.READY, RunStatus.PREPARING),
        (RunStatus.PREPARING, RunStatus.RUNNING),
        (RunStatus.RUNNING, RunStatus.COLLECTING),
        (RunStatus.COLLECTING, RunStatus.SUCCEEDED),
        (RunStatus.RUNNING, RunStatus.CANCELLED),
        (RunStatus.RUNNING, RunStatus.TIMED_OUT),
        (RunStatus.RUNNING, RunStatus.INTERRUPTED),
        (RunStatus.FAILED, RunStatus.READY),
        (RunStatus.TIMED_OUT, RunStatus.READY),
        (RunStatus.INTERRUPTED, RunStatus.READY),
    ]
    for src, dst in expected_pairs:
        assert is_valid_transition(src, dst)
        assert_valid_transition(src, dst)


def test_invalid_lifecycle_transitions_rejected() -> None:
    illegal_pairs = [
        (RunStatus.CREATED, RunStatus.RUNNING),
        (RunStatus.CREATED, RunStatus.SUCCEEDED),
        (RunStatus.READY, RunStatus.SUCCEEDED),
        (RunStatus.SUCCEEDED, RunStatus.READY),
        (RunStatus.SUCCEEDED, RunStatus.FAILED),
        (RunStatus.CANCELLED, RunStatus.READY),
        (RunStatus.UNSUPPORTED, RunStatus.READY),
        (RunStatus.COLLECTING, RunStatus.READY),
    ]
    for src, dst in illegal_pairs:
        assert not is_valid_transition(src, dst)
        with pytest.raises(LifecycleTransitionError):
            assert_valid_transition(src, dst)
    assert len(LEGAL_TRANSITIONS) == len(RunStatus)


def test_strict_json_rejects_duplicate_keys() -> None:
    raw = '{"name": "sim1", "name": "sim2", "adapter_name": "synthetic"}'
    with pytest.raises(ValidationError, match="Duplicate JSON key"):
        parse_strict_json(raw)


def test_strict_json_rejects_nonfinite_numbers() -> None:
    for bad in ("NaN", "Infinity", "-Infinity"):
        raw = f'{{"name": "sim1", "val": {bad}}}'
        with pytest.raises(ValidationError, match="Non-finite"):
            parse_strict_json(raw)


def test_oversized_json_rejected(tmp_path: Path) -> None:
    oversized_text = '{"k": "' + ("a" * (MAX_JSON_BYTES + 10)) + '"}'
    with pytest.raises(ValidationError, match="exceeds maximum size"):
        parse_strict_json(oversized_text)

    spec_file = tmp_path / "huge.json"
    spec_file.write_text(oversized_text, encoding="utf-8")
    with pytest.raises(ValidationError, match="exceeds maximum size"):
        load_strict_json_file(spec_file)


def test_oversized_string_parameter_rejected() -> None:
    with pytest.raises(ValidationError, match="exceeds maximum length"):
        ParameterEntry(key="big", value="x" * 5000)


def test_path_traversal_and_absolute_paths_rejected(tmp_path: Path) -> None:
    for bad_path in (
        "../secret.txt",
        "sub/../../escape.txt",
        "/etc/passwd",
        "C:\\Windows\\win.ini",
        ".",
    ):
        with pytest.raises(SecurityError):
            resolve_safe_relative_path(tmp_path, bad_path)


def test_spec_canonical_digest_deterministic() -> None:
    spec1 = SimulationRunSpec(
        name="beam-sim",
        adapter_name="synthetic",
        parameters=(ParameterEntry("mode", "success"), ParameterEntry("output_value", 10.0)),
        retry_policy=RetryPolicy(max_attempts=2),
        timeout_policy=TimeoutPolicy(run_timeout_seconds=10.0),
    )
    spec2 = SimulationRunSpec.from_dict(json.loads(json.dumps(spec1.to_dict())))
    assert spec1.compute_digest() == spec2.compute_digest()
