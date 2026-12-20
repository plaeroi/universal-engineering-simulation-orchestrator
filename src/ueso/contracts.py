"""Typed, versioned core domain contracts for UESO."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import TypeAlias

from ueso.errors import ValidationError
from ueso.security import (
    MAX_ARRAY_LENGTH,
    MAX_STRING_LENGTH,
    JsonValue,
    validate_bounded_string,
    validate_identifier,
)

CONTRACT_SCHEMA_VERSION = "1.0.0"

ScalarParam: TypeAlias = str | int | float | bool


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp with Z suffix."""
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class RunStatus(StrEnum):
    """Explicit simulation run lifecycle states."""

    CREATED = "CREATED"
    VALIDATING = "VALIDATING"
    READY = "READY"
    PREPARING = "PREPARING"
    RUNNING = "RUNNING"
    COLLECTING = "COLLECTING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    TIMED_OUT = "TIMED_OUT"
    INTERRUPTED = "INTERRUPTED"
    UNSUPPORTED = "UNSUPPORTED"


class SolverCapability(StrEnum):
    """Declared adapter capabilities."""

    SYNTHETIC = "SYNTHETIC"
    LOCAL_PROCESS = "LOCAL_PROCESS"
    CANCELLATION = "CANCELLATION"
    TIMEOUT = "TIMEOUT"
    DETERMINISTIC_ARTIFACTS = "DETERMINISTIC_ARTIFACTS"
    RETRY_TRANSIENT = "RETRY_TRANSIENT"
    PROGRESS_POLLING = "PROGRESS_POLLING"


class ErrorCategory(StrEnum):
    """Structured error classification for retry and diagnostics."""

    VALIDATION = "VALIDATION"
    TRANSIENT_INFRASTRUCTURE = "TRANSIENT_INFRASTRUCTURE"
    EXECUTION = "EXECUTION"
    TIMEOUT = "TIMEOUT"
    CANCELLATION = "CANCELLATION"
    ARTIFACT = "ARTIFACT"
    SECURITY = "SECURITY"
    INTERNAL = "INTERNAL"
    UNSUPPORTED = "UNSUPPORTED"


@dataclass(frozen=True, slots=True)
class ParameterEntry:
    """Typed key-value parameter entry avoiding untyped dictionaries."""

    key: str
    value: ScalarParam

    def __post_init__(self) -> None:
        validate_identifier(self.key, field_name="parameter.key")
        if isinstance(self.value, str):
            validate_bounded_string(self.value, field_name="parameter.value", allow_empty=True)
        elif isinstance(self.value, bool):
            pass
        elif isinstance(self.value, (int, float)):
            if isinstance(self.value, float) and (
                self.value != self.value or self.value in (float("inf"), float("-inf"))
            ):
                raise ValidationError("parameter.value must be finite")
        else:
            raise ValidationError(
                f"parameter.value must be str, int, float, or bool; got {type(self.value).__name__}"
            )

    def to_dict(self) -> dict[str, JsonValue]:
        return {"key": self.key, "value": self.value}

    @classmethod
    def from_dict(cls, data: dict[str, JsonValue]) -> ParameterEntry:
        key = data.get("key")
        val = data.get("value")
        if not isinstance(key, str):
            raise ValidationError("ParameterEntry.key must be a string")
        if not isinstance(val, (str, int, float, bool)):
            raise ValidationError("ParameterEntry.value must be a scalar")
        return cls(key=key, value=val)


@dataclass(frozen=True, slots=True)
class SimulationInput:
    """Typed input specification for a simulation run."""

    name: str
    relative_path: str
    media_type: str = "application/octet-stream"
    sha256: str | None = None
    size_bytes: int | None = None

    def __post_init__(self) -> None:
        validate_identifier(self.name, field_name="input.name")
        validate_bounded_string(
            self.relative_path, field_name="input.relative_path", max_length=512
        )
        validate_bounded_string(self.media_type, field_name="input.media_type", max_length=128)
        if self.sha256 is not None:
            validate_bounded_string(self.sha256, field_name="input.sha256", max_length=64)
        if self.size_bytes is not None and self.size_bytes < 0:
            raise ValidationError("input.size_bytes must be >= 0")

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "name": self.name,
            "relative_path": self.relative_path,
            "media_type": self.media_type,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
        }

    @classmethod
    def from_dict(cls, data: dict[str, JsonValue]) -> SimulationInput:
        name = data.get("name")
        rel_path = data.get("relative_path")
        media_type = data.get("media_type", "application/octet-stream")
        sha256 = data.get("sha256")
        size_bytes = data.get("size_bytes")
        if not isinstance(name, str) or not isinstance(rel_path, str):
            raise ValidationError("SimulationInput requires string name and relative_path")
        if not isinstance(media_type, str):
            raise ValidationError("SimulationInput.media_type must be a string")
        if sha256 is not None and not isinstance(sha256, str):
            raise ValidationError("SimulationInput.sha256 must be a string or null")
        if size_bytes is not None and (
            isinstance(size_bytes, bool) or not isinstance(size_bytes, int)
        ):
            raise ValidationError("SimulationInput.size_bytes must be an integer or null")
        return cls(
            name=name,
            relative_path=rel_path,
            media_type=media_type,
            sha256=sha256,
            size_bytes=size_bytes,
        )


@dataclass(frozen=True, slots=True)
class SimulationOutput:
    """Declared expected output artifact specification."""

    name: str
    artifact_type: str
    relative_path: str
    required: bool = True
    description: str = ""

    def __post_init__(self) -> None:
        validate_identifier(self.name, field_name="output.name")
        validate_identifier(self.artifact_type, field_name="output.artifact_type")
        validate_bounded_string(
            self.relative_path, field_name="output.relative_path", max_length=512
        )
        validate_bounded_string(
            self.description, field_name="output.description", max_length=1024, allow_empty=True
        )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "name": self.name,
            "artifact_type": self.artifact_type,
            "relative_path": self.relative_path,
            "required": self.required,
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, data: dict[str, JsonValue]) -> SimulationOutput:
        name = data.get("name")
        artifact_type = data.get("artifact_type")
        relative_path = data.get("relative_path")
        required = data.get("required", True)
        description = data.get("description", "")
        if (
            not isinstance(name, str)
            or not isinstance(artifact_type, str)
            or not isinstance(relative_path, str)
        ):
            raise ValidationError(
                "SimulationOutput requires name, artifact_type, and relative_path strings"
            )
        if not isinstance(required, bool):
            raise ValidationError("SimulationOutput.required must be a boolean")
        if not isinstance(description, str):
            raise ValidationError("SimulationOutput.description must be a string")
        return cls(
            name=name,
            artifact_type=artifact_type,
            relative_path=relative_path,
            required=required,
            description=description,
        )


@dataclass(frozen=True, slots=True)
class RunResources:
    """Requested resource envelope (informational/bounded in Phase 1)."""

    cpu_cores: int = 1
    memory_mb: int = 512
    scratch_mb: int = 1024

    def __post_init__(self) -> None:
        if self.cpu_cores < 1 or self.cpu_cores > 1024:
            raise ValidationError("resources.cpu_cores must be between 1 and 1024")
        if self.memory_mb < 1 or self.memory_mb > 1_048_576:
            raise ValidationError("resources.memory_mb must be between 1 and 1048576")
        if self.scratch_mb < 1 or self.scratch_mb > 10_485_760:
            raise ValidationError("resources.scratch_mb must be between 1 and 10485760")

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "cpu_cores": self.cpu_cores,
            "memory_mb": self.memory_mb,
            "scratch_mb": self.scratch_mb,
        }

    @classmethod
    def from_dict(cls, data: dict[str, JsonValue]) -> RunResources:
        cpu_raw = data.get("cpu_cores", 1)
        mem_raw = data.get("memory_mb", 512)
        scratch_raw = data.get("scratch_mb", 1024)
        if isinstance(cpu_raw, bool) or not isinstance(cpu_raw, int):
            raise ValidationError("RunResources.cpu_cores must be an integer")
        if isinstance(mem_raw, bool) or not isinstance(mem_raw, int):
            raise ValidationError("RunResources.memory_mb must be an integer")
        if isinstance(scratch_raw, bool) or not isinstance(scratch_raw, int):
            raise ValidationError("RunResources.scratch_mb must be an integer")
        return cls(cpu_cores=cpu_raw, memory_mb=mem_raw, scratch_mb=scratch_raw)


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Explicit retry policy with bounded attempts and delay."""

    max_attempts: int = 1
    initial_delay_seconds: float = 0.05
    max_delay_seconds: float = 5.0
    backoff_multiplier: float = 2.0
    retryable_error_codes: tuple[str, ...] = ("TRANSIENT_FAILURE",)

    def __post_init__(self) -> None:
        if self.max_attempts < 1 or self.max_attempts > 10:
            raise ValidationError("retry_policy.max_attempts must be between 1 and 10")
        if self.initial_delay_seconds < 0.0 or self.initial_delay_seconds > 60.0:
            raise ValidationError("retry_policy.initial_delay_seconds must be between 0 and 60")
        if self.max_delay_seconds < self.initial_delay_seconds or self.max_delay_seconds > 300.0:
            raise ValidationError(
                "retry_policy.max_delay_seconds must be >= initial_delay and <= 300"
            )
        if self.backoff_multiplier < 1.0 or self.backoff_multiplier > 10.0:
            raise ValidationError("retry_policy.backoff_multiplier must be between 1.0 and 10.0")
        if len(self.retryable_error_codes) > MAX_ARRAY_LENGTH:
            raise ValidationError("retry_policy.retryable_error_codes exceeds max array length")
        for code in self.retryable_error_codes:
            validate_identifier(code, field_name="retry_policy.retryable_error_codes[]")

    def delay_for_attempt(self, attempt_number: int) -> float:
        """Compute bounded backoff delay before retry attempt_number (>= 2)."""
        if attempt_number <= 1:
            return 0.0
        raw = self.initial_delay_seconds * (self.backoff_multiplier ** (attempt_number - 2))
        return min(raw, self.max_delay_seconds)

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "max_attempts": self.max_attempts,
            "initial_delay_seconds": self.initial_delay_seconds,
            "max_delay_seconds": self.max_delay_seconds,
            "backoff_multiplier": self.backoff_multiplier,
            "retryable_error_codes": list(self.retryable_error_codes),
        }

    @classmethod
    def from_dict(cls, data: dict[str, JsonValue]) -> RetryPolicy:
        max_attempts = data.get("max_attempts", 1)
        init_delay = data.get("initial_delay_seconds", 0.05)
        max_delay = data.get("max_delay_seconds", 5.0)
        mult = data.get("backoff_multiplier", 2.0)
        codes_raw = data.get("retryable_error_codes", ["TRANSIENT_FAILURE"])
        if isinstance(max_attempts, bool) or not isinstance(max_attempts, int):
            raise ValidationError("RetryPolicy.max_attempts must be an integer")
        if isinstance(init_delay, bool) or not isinstance(init_delay, (int, float)):
            raise ValidationError("RetryPolicy.initial_delay_seconds must be a number")
        if isinstance(max_delay, bool) or not isinstance(max_delay, (int, float)):
            raise ValidationError("RetryPolicy.max_delay_seconds must be a number")
        if isinstance(mult, bool) or not isinstance(mult, (int, float)):
            raise ValidationError("RetryPolicy.backoff_multiplier must be a number")
        if not isinstance(codes_raw, list):
            raise ValidationError("RetryPolicy.retryable_error_codes must be a list of strings")
        codes: list[str] = []
        for c in codes_raw:
            if not isinstance(c, str):
                raise ValidationError("RetryPolicy.retryable_error_codes must be a list of strings")
            codes.append(c)
        return cls(
            max_attempts=max_attempts,
            initial_delay_seconds=float(init_delay),
            max_delay_seconds=float(max_delay),
            backoff_multiplier=float(mult),
            retryable_error_codes=tuple(codes),
        )


@dataclass(frozen=True, slots=True)
class TimeoutPolicy:
    """Explicit phase timeout policy using monotonic elapsed time."""

    prepare_timeout_seconds: float = 30.0
    run_timeout_seconds: float = 300.0
    collect_timeout_seconds: float = 30.0
    cleanup_timeout_seconds: float = 15.0

    def __post_init__(self) -> None:
        for name, val in (
            ("prepare_timeout_seconds", self.prepare_timeout_seconds),
            ("run_timeout_seconds", self.run_timeout_seconds),
            ("collect_timeout_seconds", self.collect_timeout_seconds),
            ("cleanup_timeout_seconds", self.cleanup_timeout_seconds),
        ):
            if val <= 0.0 or val > 86400.0:
                raise ValidationError(f"timeout_policy.{name} must be > 0 and <= 86400")

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "prepare_timeout_seconds": self.prepare_timeout_seconds,
            "run_timeout_seconds": self.run_timeout_seconds,
            "collect_timeout_seconds": self.collect_timeout_seconds,
            "cleanup_timeout_seconds": self.cleanup_timeout_seconds,
        }

    @classmethod
    def from_dict(cls, data: dict[str, JsonValue]) -> TimeoutPolicy:
        vals: dict[str, float] = {}
        defaults = {
            "prepare_timeout_seconds": 30.0,
            "run_timeout_seconds": 300.0,
            "collect_timeout_seconds": 30.0,
            "cleanup_timeout_seconds": 15.0,
        }
        for key, default in defaults.items():
            raw = data.get(key, default)
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                raise ValidationError(f"TimeoutPolicy.{key} must be a number")
            vals[key] = float(raw)
        return cls(**vals)


@dataclass(frozen=True, slots=True)
class SimulationRunSpec:
    """Versioned, immutable simulation run specification."""

    name: str
    adapter_name: str
    schema_version: str = CONTRACT_SCHEMA_VERSION
    spec_id: str | None = None
    adapter_version: str | None = None
    inputs: tuple[SimulationInput, ...] = ()
    expected_outputs: tuple[SimulationOutput, ...] = ()
    parameters: tuple[ParameterEntry, ...] = ()
    resources: RunResources = field(default_factory=RunResources)
    retry_policy: RetryPolicy = field(default_factory=RetryPolicy)
    timeout_policy: TimeoutPolicy = field(default_factory=TimeoutPolicy)
    description: str = ""
    labels: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if self.schema_version != CONTRACT_SCHEMA_VERSION:
            raise ValidationError(
                f"Unsupported SimulationRunSpec schema_version: {self.schema_version!r}"
            )
        validate_identifier(self.name, field_name="spec.name")
        validate_identifier(self.adapter_name, field_name="spec.adapter_name")
        if self.spec_id is not None:
            validate_identifier(self.spec_id, field_name="spec.spec_id")
        if self.adapter_version is not None:
            validate_bounded_string(
                self.adapter_version, field_name="spec.adapter_version", max_length=64
            )
        validate_bounded_string(
            self.description,
            field_name="spec.description",
            max_length=MAX_STRING_LENGTH,
            allow_empty=True,
        )
        if len(self.inputs) > MAX_ARRAY_LENGTH:
            raise ValidationError("spec.inputs exceeds max array length")
        if len(self.expected_outputs) > MAX_ARRAY_LENGTH:
            raise ValidationError("spec.expected_outputs exceeds max array length")
        if len(self.parameters) > MAX_ARRAY_LENGTH:
            raise ValidationError("spec.parameters exceeds max array length")
        if len(self.labels) > MAX_ARRAY_LENGTH:
            raise ValidationError("spec.labels exceeds max array length")
        for k, v in self.labels:
            validate_identifier(k, field_name="spec.labels[].key")
            validate_bounded_string(
                v, field_name="spec.labels[].value", max_length=256, allow_empty=True
            )

    def parameter_map(self) -> dict[str, ScalarParam]:
        """Return a fresh copy of parameters as a typed mapping."""
        return {entry.key: entry.value for entry in self.parameters}

    def compute_digest(self) -> str:
        """Compute deterministic SHA-256 digest of the canonical specification."""
        canonical = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "spec_id": self.spec_id,
            "name": self.name,
            "adapter_name": self.adapter_name,
            "adapter_version": self.adapter_version,
            "inputs": [item.to_dict() for item in self.inputs],
            "expected_outputs": [item.to_dict() for item in self.expected_outputs],
            "parameters": [item.to_dict() for item in self.parameters],
            "resources": self.resources.to_dict(),
            "retry_policy": self.retry_policy.to_dict(),
            "timeout_policy": self.timeout_policy.to_dict(),
            "description": self.description,
            "labels": [[k, v] for k, v in self.labels],
        }

    @classmethod
    def from_dict(cls, data: dict[str, JsonValue]) -> SimulationRunSpec:
        schema_version = data.get("schema_version", CONTRACT_SCHEMA_VERSION)
        name = data.get("name")
        adapter_name = data.get("adapter_name")
        spec_id = data.get("spec_id")
        adapter_version = data.get("adapter_version")
        description = data.get("description", "")

        if not isinstance(schema_version, str):
            raise ValidationError("SimulationRunSpec.schema_version must be a string")
        if not isinstance(name, str) or not isinstance(adapter_name, str):
            raise ValidationError("SimulationRunSpec requires string name and adapter_name")
        if spec_id is not None and not isinstance(spec_id, str):
            raise ValidationError("SimulationRunSpec.spec_id must be a string or null")
        if adapter_version is not None and not isinstance(adapter_version, str):
            raise ValidationError("SimulationRunSpec.adapter_version must be a string or null")
        if not isinstance(description, str):
            raise ValidationError("SimulationRunSpec.description must be a string")

        inputs_raw = data.get("inputs", [])
        outputs_raw = data.get("expected_outputs", [])
        params_raw = data.get("parameters", [])
        labels_raw = data.get("labels", [])

        if not isinstance(inputs_raw, list):
            raise ValidationError("SimulationRunSpec.inputs must be a list of objects")
        if not isinstance(outputs_raw, list):
            raise ValidationError("SimulationRunSpec.expected_outputs must be a list of objects")
        if not isinstance(params_raw, list):
            raise ValidationError("SimulationRunSpec.parameters must be a list of objects")
        if not isinstance(labels_raw, list):
            raise ValidationError("SimulationRunSpec.labels must be a list of [key, value] pairs")

        inputs_list: list[SimulationInput] = []
        for x in inputs_raw:
            if not isinstance(x, dict):
                raise ValidationError("SimulationRunSpec.inputs must be a list of objects")
            inputs_list.append(SimulationInput.from_dict(x))

        outputs_list: list[SimulationOutput] = []
        for x in outputs_raw:
            if not isinstance(x, dict):
                raise ValidationError(
                    "SimulationRunSpec.expected_outputs must be a list of objects"
                )
            outputs_list.append(SimulationOutput.from_dict(x))

        params_list: list[ParameterEntry] = []
        for x in params_raw:
            if not isinstance(x, dict):
                raise ValidationError("SimulationRunSpec.parameters must be a list of objects")
            params_list.append(ParameterEntry.from_dict(x))

        labels: list[tuple[str, str]] = []
        for pair in labels_raw:
            if (
                not isinstance(pair, list)
                or len(pair) != 2
                or not isinstance(pair[0], str)
                or not isinstance(pair[1], str)
            ):
                raise ValidationError("Each label must be a [string, string] pair")
            labels.append((pair[0], pair[1]))

        res_raw = data.get("resources", {})
        retry_raw = data.get("retry_policy", {})
        timeout_raw = data.get("timeout_policy", {})
        if (
            not isinstance(res_raw, dict)
            or not isinstance(retry_raw, dict)
            or not isinstance(timeout_raw, dict)
        ):
            raise ValidationError("resources, retry_policy, and timeout_policy must be objects")

        return cls(
            schema_version=schema_version,
            spec_id=spec_id,
            name=name,
            adapter_name=adapter_name,
            adapter_version=adapter_version,
            inputs=tuple(inputs_list),
            expected_outputs=tuple(outputs_list),
            parameters=tuple(params_list),
            resources=RunResources.from_dict(res_raw),
            retry_policy=RetryPolicy.from_dict(retry_raw),
            timeout_policy=TimeoutPolicy.from_dict(timeout_raw),
            description=description,
            labels=tuple(labels),
        )


@dataclass(frozen=True, slots=True)
class SolverAdapterDescriptor:
    """Descriptor returned by adapter.describe()."""

    name: str
    version: str
    description: str
    capabilities: tuple[SolverCapability, ...]
    supported_os: tuple[str, ...] = ("windows", "linux", "darwin")
    is_available: bool = True
    availability_reason: str = "available"
    synthetic: bool = False
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "capabilities": [cap.value for cap in self.capabilities],
            "supported_os": list(self.supported_os),
            "is_available": self.is_available,
            "availability_reason": self.availability_reason,
            "synthetic": self.synthetic,
        }


@dataclass(frozen=True, slots=True)
class RunError:
    """Structured error record persisted with runs and attempts."""

    code: str
    message: str
    category: ErrorCategory
    retryable: bool = False
    timestamp: str = field(default_factory=utc_now_iso)
    attempt_number: int | None = None
    details: str = ""
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "code": self.code,
            "message": self.message,
            "category": self.category.value,
            "retryable": self.retryable,
            "timestamp": self.timestamp,
            "attempt_number": self.attempt_number,
            "details": self.details,
        }

    @classmethod
    def from_dict(cls, data: dict[str, JsonValue]) -> RunError:
        code = data.get("code")
        message = data.get("message")
        category = data.get("category")
        retryable = data.get("retryable", False)
        timestamp = data.get("timestamp", utc_now_iso())
        attempt_number = data.get("attempt_number")
        details = data.get("details", "")
        if (
            not isinstance(code, str)
            or not isinstance(message, str)
            or not isinstance(category, str)
        ):
            raise ValidationError("RunError requires code, message, and category")
        if (
            not isinstance(retryable, bool)
            or not isinstance(timestamp, str)
            or not isinstance(details, str)
        ):
            raise ValidationError("Invalid RunError field types")
        if attempt_number is not None and (
            isinstance(attempt_number, bool) or not isinstance(attempt_number, int)
        ):
            raise ValidationError("RunError.attempt_number must be int or null")
        return cls(
            code=code,
            message=message,
            category=ErrorCategory(category),
            retryable=retryable,
            timestamp=timestamp,
            attempt_number=attempt_number,
            details=details,
        )


@dataclass(frozen=True, slots=True)
class RunAttempt:
    """Record of a single execution attempt for a simulation run."""

    attempt_id: str
    run_id: str
    attempt_number: int
    status: RunStatus
    started_at: str
    finished_at: str | None = None
    exit_code: int | None = None
    worker_pid: int | None = None
    owner_token: str | None = None
    error: RunError | None = None
    synthetic: bool = False
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "attempt_id": self.attempt_id,
            "run_id": self.run_id,
            "attempt_number": self.attempt_number,
            "status": self.status.value,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "exit_code": self.exit_code,
            "worker_pid": self.worker_pid,
            "owner_token": self.owner_token,
            "error": self.error.to_dict() if self.error is not None else None,
            "synthetic": self.synthetic,
        }


@dataclass(frozen=True, slots=True)
class RunEvent:
    """Immutable state-transition event with monotonic sequence number."""

    event_id: str
    run_id: str
    sequence_number: int
    from_status: RunStatus | None
    to_status: RunStatus
    timestamp: str
    attempt_number: int | None = None
    reason: str = ""
    actor: str = "orchestrator"
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "event_id": self.event_id,
            "run_id": self.run_id,
            "sequence_number": self.sequence_number,
            "from_status": self.from_status.value if self.from_status is not None else None,
            "to_status": self.to_status.value,
            "timestamp": self.timestamp,
            "attempt_number": self.attempt_number,
            "reason": self.reason,
            "actor": self.actor,
        }


@dataclass(frozen=True, slots=True)
class ArtifactManifest:
    """Integrity-verified manifest entry for a collected simulation artifact."""

    artifact_id: str
    run_id: str
    attempt_number: int
    adapter_name: str
    relative_path: str
    artifact_type: str
    size_bytes: int
    sha256: str
    collected_at: str
    synthetic: bool = False
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "artifact_id": self.artifact_id,
            "run_id": self.run_id,
            "attempt_number": self.attempt_number,
            "adapter_name": self.adapter_name,
            "relative_path": self.relative_path,
            "artifact_type": self.artifact_type,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "collected_at": self.collected_at,
            "synthetic": self.synthetic,
        }


@dataclass(frozen=True, slots=True)
class ProvenanceRecord:
    """Execution provenance record without secrets or full environment capture."""

    provenance_id: str
    run_id: str
    attempt_number: int
    ueso_version: str
    spec_digest: str
    adapter_name: str
    adapter_version: str
    input_manifest: tuple[SimulationInput, ...]
    output_manifest: tuple[ArtifactManifest, ...]
    started_at: str
    finished_at: str | None
    terminal_status: RunStatus
    runtime_platform: str
    python_version: str
    synthetic: bool = False
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "provenance_id": self.provenance_id,
            "run_id": self.run_id,
            "attempt_number": self.attempt_number,
            "ueso_version": self.ueso_version,
            "spec_digest": self.spec_digest,
            "adapter_name": self.adapter_name,
            "adapter_version": self.adapter_version,
            "input_manifest": [item.to_dict() for item in self.input_manifest],
            "output_manifest": [item.to_dict() for item in self.output_manifest],
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "terminal_status": self.terminal_status.value,
            "runtime_platform": self.runtime_platform,
            "python_version": self.python_version,
            "synthetic": self.synthetic,
        }


@dataclass(frozen=True, slots=True)
class CancellationRequest:
    """Explicit idempotent cancellation request."""

    run_id: str
    requested_at: str = field(default_factory=utc_now_iso)
    requested_by: str = "user"
    reason: str = "Cancellation requested"
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "requested_at": self.requested_at,
            "requested_by": self.requested_by,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class SimulationRun:
    """Persisted top-level simulation run record."""

    run_id: str
    spec: SimulationRunSpec
    spec_digest: str
    status: RunStatus
    created_at: str
    updated_at: str
    current_attempt: int
    workspace_path: str
    owner_token: str | None = None
    cancellation_requested: bool = False
    last_error: RunError | None = None
    synthetic: bool = False
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "spec": self.spec.to_dict(),
            "spec_digest": self.spec_digest,
            "status": self.status.value,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "current_attempt": self.current_attempt,
            "workspace_path": self.workspace_path,
            "owner_token": self.owner_token,
            "cancellation_requested": self.cancellation_requested,
            "last_error": self.last_error.to_dict() if self.last_error is not None else None,
            "synthetic": self.synthetic,
        }


# ---------------------------------------------------------------------------
# v0.2.0 Cross-Process Ownership, Fencing, Heartbeat, and Recovery Contracts
# ---------------------------------------------------------------------------


class WorkerCapability(StrEnum):
    """Declared worker capabilities."""

    SYNTHETIC_EXECUTION = "SYNTHETIC_EXECUTION"
    LOCAL_PROCESS_EXECUTION = "LOCAL_PROCESS_EXECUTION"
    HEARTBEAT_RENEWAL = "HEARTBEAT_RENEWAL"
    CRASH_RECOVERY = "CRASH_RECOVERY"


class OwnershipStatus(StrEnum):
    """Lifecycle status of a run lease."""

    UNOWNED = "UNOWNED"
    ACTIVE = "ACTIVE"
    EXPIRED = "EXPIRED"
    RELEASED = "RELEASED"
    REVOKED = "REVOKED"
    SUPERSEDED = "SUPERSEDED"


class RecoveryClassification(StrEnum):
    """Structured recovery classification for interrupted or expired runs."""

    RECOVERABLE = "RECOVERABLE"
    ACTIVE_OWNER = "ACTIVE_OWNER"
    LEASE_EXPIRED = "LEASE_EXPIRED"
    PROCESS_ALIVE = "PROCESS_ALIVE"
    PROCESS_MISSING = "PROCESS_MISSING"
    PROCESS_AMBIGUOUS = "PROCESS_AMBIGUOUS"
    INTERRUPTED = "INTERRUPTED"
    MANUAL_RECONCILIATION_REQUIRED = "MANUAL_RECONCILIATION_REQUIRED"


@dataclass(frozen=True, slots=True)
class WorkerIdentity:
    """Unique identity of a UESO worker process."""

    worker_id: str
    pid: int
    started_at: str
    hostname: str = "localhost"
    capabilities: tuple[WorkerCapability, ...] = (
        WorkerCapability.SYNTHETIC_EXECUTION,
        WorkerCapability.HEARTBEAT_RENEWAL,
        WorkerCapability.CRASH_RECOVERY,
    )
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        validate_identifier(self.worker_id, field_name="worker.worker_id")
        if self.pid <= 0:
            raise ValidationError("worker.pid must be > 0")
        validate_bounded_string(self.hostname, field_name="worker.hostname", max_length=256)

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "worker_id": self.worker_id,
            "pid": self.pid,
            "started_at": self.started_at,
            "hostname": self.hostname,
            "capabilities": [c.value for c in self.capabilities],
        }


@dataclass(frozen=True, slots=True)
class WorkerSession:
    """Registered worker session stored in SQLite."""

    session_id: str
    worker_id: str
    pid: int
    hostname: str
    started_at: str
    last_heartbeat_at: str
    capabilities: tuple[WorkerCapability, ...]
    status: str = "ACTIVE"
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "session_id": self.session_id,
            "worker_id": self.worker_id,
            "pid": self.pid,
            "hostname": self.hostname,
            "started_at": self.started_at,
            "last_heartbeat_at": self.last_heartbeat_at,
            "capabilities": [c.value for c in self.capabilities],
            "status": self.status,
        }


@dataclass(frozen=True, slots=True)
class LeasePolicy:
    """Bounded lease, heartbeat, and contention timing policy."""

    lease_duration_seconds: float = 15.0
    heartbeat_interval_seconds: float = 3.0
    acquisition_timeout_seconds: float = 2.0
    busy_retry_delay_seconds: float = 0.02
    max_renewal_failures: int = 2
    recovery_grace_period_seconds: float = 1.0
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        for name, val in (
            ("lease_duration_seconds", self.lease_duration_seconds),
            ("heartbeat_interval_seconds", self.heartbeat_interval_seconds),
            ("acquisition_timeout_seconds", self.acquisition_timeout_seconds),
            ("busy_retry_delay_seconds", self.busy_retry_delay_seconds),
            ("recovery_grace_period_seconds", self.recovery_grace_period_seconds),
        ):
            if not math.isfinite(val) or val <= 0.0:
                raise ValidationError(f"lease_policy.{name} must be finite and > 0")
        if self.heartbeat_interval_seconds >= self.lease_duration_seconds:
            raise ValidationError(
                "lease_policy.heartbeat_interval_seconds must be < lease_duration_seconds"
            )
        if self.max_renewal_failures < 0 or self.max_renewal_failures > 20:
            raise ValidationError("lease_policy.max_renewal_failures must be in [0, 20]")

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "lease_duration_seconds": self.lease_duration_seconds,
            "heartbeat_interval_seconds": self.heartbeat_interval_seconds,
            "acquisition_timeout_seconds": self.acquisition_timeout_seconds,
            "busy_retry_delay_seconds": self.busy_retry_delay_seconds,
            "max_renewal_failures": self.max_renewal_failures,
            "recovery_grace_period_seconds": self.recovery_grace_period_seconds,
        }


@dataclass(frozen=True, slots=True)
class FencingToken:
    """Monotonic fencing token protecting all run-state mutations."""

    run_id: str
    fencing_epoch: int
    worker_session_id: str
    lease_id: str
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.fencing_epoch < 1:
            raise ValidationError("FencingToken.fencing_epoch must be >= 1")

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "fencing_epoch": self.fencing_epoch,
            "worker_session_id": self.worker_session_id,
            "lease_id": self.lease_id,
        }


@dataclass(frozen=True, slots=True)
class LeaseToken:
    """Complete lease capability token issued to an acquiring worker."""

    lease_id: str
    run_id: str
    attempt_id: str | None
    worker_id: str
    worker_session_id: str
    fencing_epoch: int
    schema_version: str = CONTRACT_SCHEMA_VERSION

    @property
    def fencing_token(self) -> FencingToken:
        return FencingToken(
            run_id=self.run_id,
            fencing_epoch=self.fencing_epoch,
            worker_session_id=self.worker_session_id,
            lease_id=self.lease_id,
        )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "lease_id": self.lease_id,
            "run_id": self.run_id,
            "attempt_id": self.attempt_id,
            "worker_id": self.worker_id,
            "worker_session_id": self.worker_session_id,
            "fencing_epoch": self.fencing_epoch,
        }


@dataclass(frozen=True, slots=True)
class RunLease:
    """Persisted lease record for cross-process run ownership."""

    lease_id: str
    run_id: str
    attempt_id: str | None
    worker_id: str
    worker_session_id: str
    fencing_epoch: int
    acquired_at: str
    expires_at: str
    last_heartbeat_at: str
    status: OwnershipStatus
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "lease_id": self.lease_id,
            "run_id": self.run_id,
            "attempt_id": self.attempt_id,
            "worker_id": self.worker_id,
            "worker_session_id": self.worker_session_id,
            "fencing_epoch": self.fencing_epoch,
            "acquired_at": self.acquired_at,
            "expires_at": self.expires_at,
            "last_heartbeat_at": self.last_heartbeat_at,
            "status": self.status.value,
        }


@dataclass(frozen=True, slots=True)
class HeartbeatRecord:
    """Audit record of a lease heartbeat renewal."""

    heartbeat_id: str
    lease_id: str
    run_id: str
    worker_session_id: str
    fencing_epoch: int
    recorded_at: str
    expires_at: str
    status: OwnershipStatus
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "heartbeat_id": self.heartbeat_id,
            "lease_id": self.lease_id,
            "run_id": self.run_id,
            "worker_session_id": self.worker_session_id,
            "fencing_epoch": self.fencing_epoch,
            "recorded_at": self.recorded_at,
            "expires_at": self.expires_at,
            "status": self.status.value,
        }


@dataclass(frozen=True, slots=True)
class ProcessIdentity:
    """OS process identity evidence recorded at launch for safe reconciliation."""

    pid: int
    pgid: int | None
    executable: str
    launch_timestamp: str
    worker_session_id: str
    attempt_id: str
    process_create_time: str | None = None
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "pid": self.pid,
            "pgid": self.pgid,
            "executable": self.executable,
            "launch_timestamp": self.launch_timestamp,
            "worker_session_id": self.worker_session_id,
            "attempt_id": self.attempt_id,
            "process_create_time": self.process_create_time,
        }

    @classmethod
    def from_dict(cls, data: dict[str, JsonValue]) -> ProcessIdentity:
        pid = data.get("pid")
        pgid = data.get("pgid")
        executable = data.get("executable")
        launch_timestamp = data.get("launch_timestamp")
        worker_session_id = data.get("worker_session_id")
        attempt_id = data.get("attempt_id")
        process_create_time = data.get("process_create_time")
        if isinstance(pid, bool) or not isinstance(pid, int):
            raise ValidationError("ProcessIdentity.pid must be an integer")
        if pgid is not None and (isinstance(pgid, bool) or not isinstance(pgid, int)):
            raise ValidationError("ProcessIdentity.pgid must be an integer or null")
        if (
            not isinstance(executable, str)
            or not isinstance(launch_timestamp, str)
            or not isinstance(worker_session_id, str)
            or not isinstance(attempt_id, str)
        ):
            raise ValidationError("ProcessIdentity missing required string fields")
        if process_create_time is not None and not isinstance(process_create_time, str):
            raise ValidationError("ProcessIdentity.process_create_time must be a string or null")
        return cls(
            pid=pid,
            pgid=pgid,
            executable=executable,
            launch_timestamp=launch_timestamp,
            worker_session_id=worker_session_id,
            attempt_id=attempt_id,
            process_create_time=process_create_time,
        )


@dataclass(frozen=True, slots=True)
class RecoveryEvidence:
    """Diagnostic evidence collected during crash recovery or reconciliation."""

    run_id: str
    attempt_id: str | None
    lease_status: OwnershipStatus
    worker_session_id: str | None
    fencing_epoch: int
    process_identity: ProcessIdentity | None
    classification: RecoveryClassification
    details: str
    checked_at: str = field(default_factory=utc_now_iso)
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "attempt_id": self.attempt_id,
            "lease_status": self.lease_status.value,
            "worker_session_id": self.worker_session_id,
            "fencing_epoch": self.fencing_epoch,
            "process_identity": (
                self.process_identity.to_dict() if self.process_identity is not None else None
            ),
            "classification": self.classification.value,
            "details": self.details,
            "checked_at": self.checked_at,
        }


@dataclass(frozen=True, slots=True)
class RecoveryDecision:
    """Persisted recovery/reconciliation decision."""

    decision_id: str
    run_id: str
    classification: RecoveryClassification
    action_taken: str
    safe_to_retry: bool
    reason: str
    evidence: RecoveryEvidence
    decided_at: str = field(default_factory=utc_now_iso)
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "decision_id": self.decision_id,
            "run_id": self.run_id,
            "classification": self.classification.value,
            "action_taken": self.action_taken,
            "safe_to_retry": self.safe_to_retry,
            "reason": self.reason,
            "evidence": self.evidence.to_dict(),
            "decided_at": self.decided_at,
        }


class ReservationState(StrEnum):
    """Durable compute-reservation lifecycle states."""

    REQUESTED = "REQUESTED"
    ADMITTED = "ADMITTED"
    RELEASE_PENDING = "RELEASE_PENDING"
    RELEASED = "RELEASED"
    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"


@dataclass(frozen=True, slots=True)
class ComputeReservationRecord:
    """Durable compute reservation ownership record persisted in SQLite."""

    reservation_id: str
    run_id: str
    attempt_number: int
    assignment_id: str | None
    worker_id: str
    resources: RunResources
    owner_session_id: str
    fencing_epoch: int
    state: ReservationState
    release_outcome: str | None = None
    failure_classification: str | None = None
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    last_reconciled_at: str | None = None
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "reservation_id": self.reservation_id,
            "run_id": self.run_id,
            "attempt_number": self.attempt_number,
            "assignment_id": self.assignment_id,
            "worker_id": self.worker_id,
            "resources": self.resources.to_dict(),
            "owner_session_id": self.owner_session_id,
            "fencing_epoch": self.fencing_epoch,
            "state": self.state.value,
            "release_outcome": self.release_outcome,
            "failure_classification": self.failure_classification,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "last_reconciled_at": self.last_reconciled_at,
        }


@dataclass(frozen=True, slots=True)
class IntegrationJournalRecord:
    """Durable append-only cross-component integration event journal entry."""

    journal_id: str
    correlation_id: str
    sequence_number: int
    stage: str
    component: str
    run_id: str
    attempt_number: int
    outcome: str
    error_code: str | None = None
    duration_ms: float = 0.0
    recorded_at: str = field(default_factory=utc_now_iso)
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "journal_id": self.journal_id,
            "correlation_id": self.correlation_id,
            "sequence_number": self.sequence_number,
            "stage": self.stage,
            "component": self.component,
            "run_id": self.run_id,
            "attempt_number": self.attempt_number,
            "outcome": self.outcome,
            "error_code": self.error_code,
            "duration_ms": self.duration_ms,
            "recorded_at": self.recorded_at,
        }
