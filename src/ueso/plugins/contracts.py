"""Versioned plugin contracts, trust levels, capabilities, and solver I/O models."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING

from ueso.contracts import (
    CONTRACT_SCHEMA_VERSION,
    ArtifactManifest,
    ProvenanceRecord,
    RunResources,
    SimulationInput,
    SimulationOutput,
    utc_now_iso,
)
from ueso.errors import PluginIncompatibleError, SecurityError, ValidationError
from ueso.security import MAX_ARRAY_LENGTH, JsonValue, validate_bounded_string

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

PLUGIN_MANIFEST_SCHEMA_VERSION = "1.0.0"
ADAPTER_API_VERSION = "1.0.0"

_PLUGIN_ID_RE = re.compile(r"^[a-z0-9]+(?:\.[a-z0-9-]+)+$")
_SEMVER_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[A-Za-z0-9.-]+)?$")
_RESERVED_PLUGIN_IDS = frozenset({"all", "system", "default", "null", "none"})


def validate_plugin_id(plugin_id: str) -> str:
    """Validate a namespaced plugin identifier (e.g. 'org.ueso.synthetic')."""
    if not isinstance(plugin_id, str):
        raise ValidationError("plugin_id must be a string")
    if "\x00" in plugin_id:
        raise SecurityError("plugin_id contains null byte")
    if len(plugin_id) > 128:
        raise ValidationError("plugin_id exceeds maximum length 128")
    if plugin_id.lower() in _RESERVED_PLUGIN_IDS:
        raise ValidationError(f"Reserved plugin_id rejected: {plugin_id!r}")
    if not _PLUGIN_ID_RE.fullmatch(plugin_id):
        raise ValidationError(
            f"plugin_id must be lowercase namespaced (e.g. 'org.example.solver'); got {plugin_id!r}"
        )
    return plugin_id


def parse_semver(version: str, *, field_name: str = "version") -> tuple[int, int, int]:
    """Parse a strict SemVer major.minor.patch string."""
    if not isinstance(version, str):
        raise ValidationError(f"{field_name} must be a string")
    m = _SEMVER_RE.fullmatch(version)
    if m is None:
        raise ValidationError(f"{field_name} must be valid SemVer (got {version!r})")
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def negotiate_api_compatibility(adapter_api_version: str) -> tuple[bool, str]:
    """Check whether adapter_api_version is compatible with ADAPTER_API_VERSION."""
    try:
        req_maj, req_min, _ = parse_semver(adapter_api_version, field_name="adapter_api_version")
    except ValidationError as exc:
        return False, str(exc)
    cur_maj, cur_min, _ = parse_semver(ADAPTER_API_VERSION, field_name="ADAPTER_API_VERSION")
    if req_maj != cur_maj:
        return (
            False,
            f"Incompatible adapter API major version {req_maj} (host supports {cur_maj}.x)",
        )
    if req_min > cur_min:
        return (
            False,
            f"Plugin requires newer adapter API minor version {req_maj}.{req_min} "
            f"(host supports {cur_maj}.{cur_min})",
        )
    return True, "compatible"


class PluginTrustLevel(StrEnum):
    """Explicit trust classification for discovered and registered plugins."""

    BUILTIN = "BUILTIN"
    TRUSTED_LOCAL = "TRUSTED_LOCAL"
    UNTRUSTED_DISCOVERED = "UNTRUSTED_DISCOVERED"
    DISABLED = "DISABLED"


class PluginRegistryState(StrEnum):
    """Lifecycle states for a plugin inside PluginRegistry."""

    DISCOVERED = "DISCOVERED"
    VALIDATED = "VALIDATED"
    INCOMPATIBLE = "INCOMPATIBLE"
    DISABLED = "DISABLED"
    AVAILABLE = "AVAILABLE"
    UNAVAILABLE = "UNAVAILABLE"
    FAILED = "FAILED"


class PluginCapability(StrEnum):
    """Fine-grained plugin capability vocabulary."""

    SOLVER_DISCOVER = "solver.discover"
    SOLVER_VALIDATE = "solver.validate"
    SOLVER_PREPARE = "solver.prepare"
    SOLVER_EXECUTE = "solver.execute"
    SOLVER_CANCEL = "solver.cancel"
    SOLVER_COLLECT = "solver.collect"
    SOLVER_HEALTH = "solver.health"
    ARTIFACT_READ = "artifact.read"
    ARTIFACT_WRITE = "artifact.write"
    PROVENANCE_EMIT = "provenance.emit"


class FailureCategory(StrEnum):
    """Structured failure taxonomy for plugin orchestration and retry safety."""

    CONFIGURATION_INVALID = "CONFIGURATION_INVALID"
    PLUGIN_INCOMPATIBLE = "PLUGIN_INCOMPATIBLE"
    PLUGIN_UNAVAILABLE = "PLUGIN_UNAVAILABLE"
    EXECUTION_NOT_AUTHORIZED = "EXECUTION_NOT_AUTHORIZED"
    INPUT_ARTIFACT_INVALID = "INPUT_ARTIFACT_INVALID"
    PROCESS_LAUNCH_FAILED = "PROCESS_LAUNCH_FAILED"
    PROCESS_TIMEOUT = "PROCESS_TIMEOUT"
    PROCESS_EXIT_NONZERO = "PROCESS_EXIT_NONZERO"
    OUTPUT_ARTIFACT_MISSING = "OUTPUT_ARTIFACT_MISSING"
    OUTPUT_ARTIFACT_INVALID = "OUTPUT_ARTIFACT_INVALID"
    OWNERSHIP_LOST = "OWNERSHIP_LOST"
    CANCELLED = "CANCELLED"
    INTERNAL_ERROR = "INTERNAL_ERROR"


NON_RETRYABLE_FAILURE_CATEGORIES: frozenset[FailureCategory] = frozenset(
    {
        FailureCategory.CONFIGURATION_INVALID,
        FailureCategory.PLUGIN_INCOMPATIBLE,
        FailureCategory.EXECUTION_NOT_AUTHORIZED,
        FailureCategory.INPUT_ARTIFACT_INVALID,
        FailureCategory.OWNERSHIP_LOST,
        FailureCategory.CANCELLED,
    }
)


def _validate_str_tuple(
    items: Sequence[str], *, field_name: str, allow_empty_seq: bool = False
) -> tuple[str, ...]:
    if len(items) > MAX_ARRAY_LENGTH:
        raise ValidationError(f"{field_name} exceeds maximum length {MAX_ARRAY_LENGTH}")
    if not allow_empty_seq and len(items) == 0:
        raise ValidationError(f"{field_name} must not be empty")
    out: list[str] = []
    for item in items:
        out.append(validate_bounded_string(item, field_name=f"{field_name}[]", max_length=256))
    return tuple(out)


@dataclass(frozen=True, slots=True)
class PluginManifest:
    """Versioned, validated plugin metadata manifest."""

    plugin_id: str
    name: str
    plugin_version: str
    manifest_schema_version: str
    adapter_api_version: str
    description: str
    provider: str
    supported_os: tuple[str, ...]
    supported_domains: tuple[str, ...]
    supported_execution_modes: tuple[str, ...]
    required_capabilities: tuple[PluginCapability, ...]
    optional_capabilities: tuple[PluginCapability, ...] = ()
    input_contract_version: str = CONTRACT_SCHEMA_VERSION
    output_contract_version: str = CONTRACT_SCHEMA_VERSION
    artifact_formats: tuple[str, ...] = ("json", "text")
    trust_level: PluginTrustLevel = PluginTrustLevel.UNTRUSTED_DISCOVERED
    config_schema_version: str = "1.0.0"
    documentation_url: str = ""
    license_id: str = "Apache-2.0"
    external_solver_name: str = ""
    external_solver_version_req: str = ""
    capability_limitations: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        validate_plugin_id(self.plugin_id)
        validate_bounded_string(self.name, field_name="manifest.name", max_length=128)
        parse_semver(self.plugin_version, field_name="manifest.plugin_version")
        if self.manifest_schema_version != PLUGIN_MANIFEST_SCHEMA_VERSION:
            raise PluginIncompatibleError(
                f"Unsupported manifest_schema_version {self.manifest_schema_version!r} "
                f"(expected {PLUGIN_MANIFEST_SCHEMA_VERSION!r})"
            )
        parse_semver(self.adapter_api_version, field_name="manifest.adapter_api_version")
        validate_bounded_string(
            self.description, field_name="manifest.description", max_length=2048
        )
        validate_bounded_string(self.provider, field_name="manifest.provider", max_length=128)
        _validate_str_tuple(self.supported_os, field_name="manifest.supported_os")
        _validate_str_tuple(self.supported_domains, field_name="manifest.supported_domains")
        _validate_str_tuple(
            self.supported_execution_modes, field_name="manifest.supported_execution_modes"
        )
        if len(self.required_capabilities) == 0:
            raise ValidationError("manifest.required_capabilities must not be empty")
        _validate_str_tuple(self.artifact_formats, field_name="manifest.artifact_formats")
        validate_bounded_string(
            self.documentation_url,
            field_name="manifest.documentation_url",
            max_length=512,
            allow_empty=True,
        )
        validate_bounded_string(
            self.license_id, field_name="manifest.license_id", max_length=64, allow_empty=True
        )
        validate_bounded_string(
            self.external_solver_name,
            field_name="manifest.external_solver_name",
            max_length=128,
            allow_empty=True,
        )
        validate_bounded_string(
            self.external_solver_version_req,
            field_name="manifest.external_solver_version_req",
            max_length=64,
            allow_empty=True,
        )
        _validate_str_tuple(
            self.capability_limitations,
            field_name="manifest.capability_limitations",
            allow_empty_seq=True,
        )

    def digest(self) -> str:
        """Compute canonical SHA-256 digest of the manifest."""
        import json

        canonical = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "plugin_id": self.plugin_id,
            "name": self.name,
            "plugin_version": self.plugin_version,
            "manifest_schema_version": self.manifest_schema_version,
            "adapter_api_version": self.adapter_api_version,
            "description": self.description,
            "provider": self.provider,
            "supported_os": list(self.supported_os),
            "supported_domains": list(self.supported_domains),
            "supported_execution_modes": list(self.supported_execution_modes),
            "required_capabilities": [c.value for c in self.required_capabilities],
            "optional_capabilities": [c.value for c in self.optional_capabilities],
            "input_contract_version": self.input_contract_version,
            "output_contract_version": self.output_contract_version,
            "artifact_formats": list(self.artifact_formats),
            "trust_level": self.trust_level.value,
            "config_schema_version": self.config_schema_version,
            "documentation_url": self.documentation_url,
            "license_id": self.license_id,
            "external_solver_name": self.external_solver_name,
            "external_solver_version_req": self.external_solver_version_req,
            "capability_limitations": list(self.capability_limitations),
        }

    @classmethod
    def from_dict(cls, data: dict[str, JsonValue]) -> PluginManifest:
        def _req_str(key: str) -> str:
            val = data.get(key)
            if not isinstance(val, str):
                raise ValidationError(f"PluginManifest.{key} must be a string")
            return val

        def _req_str_list(key: str) -> tuple[str, ...]:
            val = data.get(key)
            if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                raise ValidationError(f"PluginManifest.{key} must be a list of strings")
            return tuple(x for x in val if isinstance(x, str))

        def _cap_tuple(key: str, *, required: bool) -> tuple[PluginCapability, ...]:
            raw = data.get(key, [] if not required else None)
            if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
                raise ValidationError(f"PluginManifest.{key} must be a list of capabilities")
            caps: list[PluginCapability] = []
            for item in raw:
                if isinstance(item, str):
                    try:
                        caps.append(PluginCapability(item))
                    except ValueError as exc:
                        raise ValidationError(f"Invalid capability {item!r} in {key}") from exc
            return tuple(caps)

        trust_raw = data.get("trust_level", PluginTrustLevel.UNTRUSTED_DISCOVERED.value)
        if not isinstance(trust_raw, str):
            raise ValidationError("PluginManifest.trust_level must be a string")
        try:
            trust = PluginTrustLevel(trust_raw)
        except ValueError as exc:
            raise ValidationError(f"Invalid trust_level: {trust_raw!r}") from exc

        opt_lim = data.get("capability_limitations", [])
        if not isinstance(opt_lim, list) or not all(isinstance(x, str) for x in opt_lim):
            raise ValidationError("PluginManifest.capability_limitations must be a list of strings")

        doc_url = data.get("documentation_url", "")
        lic = data.get("license_id", "Apache-2.0")
        ext_name = data.get("external_solver_name", "")
        ext_ver = data.get("external_solver_version_req", "")
        in_ver = data.get("input_contract_version", CONTRACT_SCHEMA_VERSION)
        out_ver = data.get("output_contract_version", CONTRACT_SCHEMA_VERSION)
        cfg_ver = data.get("config_schema_version", "1.0.0")
        for k, v in (
            ("documentation_url", doc_url),
            ("license_id", lic),
            ("external_solver_name", ext_name),
            ("external_solver_version_req", ext_ver),
            ("input_contract_version", in_ver),
            ("output_contract_version", out_ver),
            ("config_schema_version", cfg_ver),
        ):
            if not isinstance(v, str):
                raise ValidationError(f"PluginManifest.{k} must be a string")

        return cls(
            plugin_id=_req_str("plugin_id"),
            name=_req_str("name"),
            plugin_version=_req_str("plugin_version"),
            manifest_schema_version=_req_str("manifest_schema_version"),
            adapter_api_version=_req_str("adapter_api_version"),
            description=_req_str("description"),
            provider=_req_str("provider"),
            supported_os=_req_str_list("supported_os"),
            supported_domains=_req_str_list("supported_domains"),
            supported_execution_modes=_req_str_list("supported_execution_modes"),
            required_capabilities=_cap_tuple("required_capabilities", required=True),
            optional_capabilities=_cap_tuple("optional_capabilities", required=False),
            input_contract_version=in_ver,  # type: ignore[arg-type]
            output_contract_version=out_ver,  # type: ignore[arg-type]
            artifact_formats=_req_str_list("artifact_formats"),
            trust_level=trust,
            config_schema_version=cfg_ver,  # type: ignore[arg-type]
            documentation_url=doc_url,  # type: ignore[arg-type]
            license_id=lic,  # type: ignore[arg-type]
            external_solver_name=ext_name,  # type: ignore[arg-type]
            external_solver_version_req=ext_ver,  # type: ignore[arg-type]
            capability_limitations=tuple(x for x in opt_lim if isinstance(x, str)),
        )


@dataclass(frozen=True, slots=True)
class ExecutionAuthorization:
    """Explicit local authorization record required before running external plugins."""

    plugin_id: str
    adapter_ref: str
    executable: Path | None = None
    allowed_args_template: tuple[str, ...] = ()
    allowed_working_dir: Path | None = None
    allowed_env_vars: tuple[str, ...] = ()
    max_memory_mb: int = 2048
    max_walltime_seconds: float = 3600.0
    expected_executable_sha256: str | None = None
    authorized_by: str = "administrator"
    authorized_at: str = field(default_factory=utc_now_iso)

    def __post_init__(self) -> None:
        validate_plugin_id(self.plugin_id)
        validate_bounded_string(self.adapter_ref, field_name="auth.adapter_ref", max_length=256)
        if self.executable is not None:
            if not self.executable.is_absolute():
                raise SecurityError("ExecutionAuthorization.executable must be an absolute path")
            if "\x00" in str(self.executable):
                raise SecurityError("ExecutionAuthorization.executable contains null byte")
        for arg in self.allowed_args_template:
            if "\x00" in arg:
                raise SecurityError(
                    "ExecutionAuthorization.allowed_args_template contains null byte"
                )
        if self.allowed_working_dir is not None and not self.allowed_working_dir.is_absolute():
            raise SecurityError(
                "ExecutionAuthorization.allowed_working_dir must be an absolute path"
            )
        if self.max_memory_mb < 1 or self.max_walltime_seconds <= 0.0:
            raise ValidationError("ExecutionAuthorization resource limits must be positive")
        if self.expected_executable_sha256 is not None and (
            len(self.expected_executable_sha256) != 64
        ):
            raise ValidationError(
                "ExecutionAuthorization.expected_executable_sha256 must be 64-char hex"
            )

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "plugin_id": self.plugin_id,
            "adapter_ref": self.adapter_ref,
            "executable": str(self.executable) if self.executable is not None else None,
            "allowed_args_template": list(self.allowed_args_template),
            "allowed_working_dir": (
                str(self.allowed_working_dir) if self.allowed_working_dir is not None else None
            ),
            "allowed_env_vars": list(self.allowed_env_vars),
            "max_memory_mb": self.max_memory_mb,
            "max_walltime_seconds": self.max_walltime_seconds,
            "expected_executable_sha256": self.expected_executable_sha256,
            "authorized_by": self.authorized_by,
            "authorized_at": self.authorized_at,
        }


@dataclass(frozen=True, slots=True)
class PluginHealthStatus:
    """Health diagnostic emitted by a plugin adapter."""

    plugin_id: str
    healthy: bool
    state: PluginRegistryState
    message: str
    checked_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "plugin_id": self.plugin_id,
            "healthy": self.healthy,
            "state": self.state.value,
            "message": self.message,
            "checked_at": self.checked_at,
        }


@dataclass(frozen=True, slots=True)
class PluginRecord:
    """Registry record pairing a validated manifest with runtime trust & state."""

    manifest: PluginManifest
    state: PluginRegistryState
    trust_level: PluginTrustLevel
    compatible: bool
    compatibility_reason: str
    authorized: bool
    source: str = "builtin"

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "manifest": self.manifest.to_dict(),
            "state": self.state.value,
            "trust_level": self.trust_level.value,
            "compatible": self.compatible,
            "compatibility_reason": self.compatibility_reason,
            "authorized": self.authorized,
            "source": self.source,
        }


@dataclass(frozen=True, slots=True)
class SolverInputContract:
    """Versioned solver adapter input contract."""

    run_id: str
    plugin_id: str
    parameters: tuple[tuple[str, str | int | float | bool], ...]
    inputs: tuple[SimulationInput, ...]
    resources: RunResources
    expected_outputs: tuple[SimulationOutput, ...]
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "plugin_id": self.plugin_id,
            "parameters": [[k, v] for k, v in self.parameters],
            "inputs": [i.to_dict() for i in self.inputs],
            "resources": self.resources.to_dict(),
            "expected_outputs": [o.to_dict() for o in self.expected_outputs],
        }


@dataclass(frozen=True, slots=True)
class SolverOutputContract:
    """Versioned solver adapter output contract."""

    run_id: str
    attempt_id: str
    plugin_id: str
    status: str
    output_artifacts: tuple[ArtifactManifest, ...]
    diagnostics: str
    exit_code: int | None
    failure_category: FailureCategory | None
    provenance: ProvenanceRecord | None
    schema_version: str = CONTRACT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "attempt_id": self.attempt_id,
            "plugin_id": self.plugin_id,
            "status": self.status,
            "output_artifacts": [a.to_dict() for a in self.output_artifacts],
            "diagnostics": self.diagnostics,
            "exit_code": self.exit_code,
            "failure_category": (
                self.failure_category.value if self.failure_category is not None else None
            ),
            "provenance": self.provenance.to_dict() if self.provenance is not None else None,
        }
