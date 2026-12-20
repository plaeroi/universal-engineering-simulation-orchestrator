"""Thread-safe plugin registry with compatibility negotiation and default-deny authorization."""

from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ueso.errors import (
    PluginConflictError,
    PluginIncompatibleError,
    PluginNotFoundError,
    PluginUnauthorizedError,
    SecurityError,
)
from ueso.plugins.contracts import (
    ExecutionAuthorization,
    PluginCapability,
    PluginHealthStatus,
    PluginManifest,
    PluginRecord,
    PluginRegistryState,
    PluginTrustLevel,
    negotiate_api_compatibility,
)
from ueso.plugins.discovery import discover_manifests_in_dir

if TYPE_CHECKING:
    from pathlib import Path

    from ueso.adapters.base import SolverAdapter


@dataclass(slots=True)
class _PluginEntry:
    manifest: PluginManifest
    state: PluginRegistryState
    trust_level: PluginTrustLevel
    compatible: bool
    compatibility_reason: str
    authorized: bool
    source: str
    adapter: SolverAdapter | None = None
    authorization: ExecutionAuthorization | None = None


class PluginRegistry:
    """Thread-safe registry for discovered manifests, adapters, and authorizations."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._entries: dict[str, _PluginEntry] = {}

    def register_manifest(
        self,
        manifest: PluginManifest,
        *,
        source: str = "discovered",
    ) -> PluginRecord:
        """Register a validated manifest without importing or authorizing execution."""
        compat, reason = negotiate_api_compatibility(manifest.adapter_api_version)
        state = PluginRegistryState.VALIDATED if compat else PluginRegistryState.INCOMPATIBLE
        if manifest.trust_level == PluginTrustLevel.DISABLED:
            state = PluginRegistryState.DISABLED

        with self._lock:
            existing = self._entries.get(manifest.plugin_id)
            if existing is not None:
                if (
                    existing.manifest.plugin_version == manifest.plugin_version
                    and existing.manifest.digest() == manifest.digest()
                ):
                    return self._to_record(existing)
                raise PluginConflictError(
                    f"Conflicting registration for plugin {manifest.plugin_id!r}: "
                    f"existing {existing.manifest.plugin_version} ({existing.manifest.provider}) "
                    f"vs new {manifest.plugin_version} ({manifest.provider})"
                )

            entry = _PluginEntry(
                manifest=manifest,
                state=state,
                trust_level=manifest.trust_level,
                compatible=compat,
                compatibility_reason=reason,
                authorized=False,
                source=source,
            )
            self._entries[manifest.plugin_id] = entry
            return self._to_record(entry)

    def register_adapter(
        self,
        manifest: PluginManifest,
        adapter: SolverAdapter,
        *,
        source: str = "builtin",
        auto_authorize: bool = False,
    ) -> PluginRecord:
        """Register a manifest together with a concrete SolverAdapter implementation."""
        compat, reason = negotiate_api_compatibility(manifest.adapter_api_version)
        if not compat:
            raise PluginIncompatibleError(reason)

        desc = adapter.describe()
        if manifest.trust_level == PluginTrustLevel.DISABLED:
            state = PluginRegistryState.DISABLED
            authorized = False
        elif auto_authorize:
            state = (
                PluginRegistryState.AVAILABLE
                if desc.is_available
                else PluginRegistryState.UNAVAILABLE
            )
            authorized = True
        else:
            state = (
                PluginRegistryState.AVAILABLE
                if desc.is_available
                else PluginRegistryState.UNAVAILABLE
            )
            authorized = False

        with self._lock:
            existing = self._entries.get(manifest.plugin_id)
            if existing is not None and (
                existing.manifest.plugin_version != manifest.plugin_version
                or existing.manifest.provider != manifest.provider
            ):
                raise PluginConflictError(
                    f"Conflicting adapter registration for {manifest.plugin_id!r}"
                )
            entry = _PluginEntry(
                manifest=manifest,
                state=state,
                trust_level=manifest.trust_level,
                compatible=True,
                compatibility_reason="compatible",
                authorized=authorized,
                source=source,
                adapter=adapter,
                authorization=existing.authorization if existing is not None else None,
            )
            if entry.authorization is not None:
                entry.authorized = True
            self._entries[manifest.plugin_id] = entry
            return self._to_record(entry)

    def discover_directory(self, plugin_dir: Path) -> list[PluginRecord]:
        """Safely discover and register manifests from plugin_dir without executing code."""
        discovered = discover_manifests_in_dir(plugin_dir)
        records: list[PluginRecord] = []
        for path, manifest in discovered:
            records.append(self.register_manifest(manifest, source=str(path)))
        return records

    def authorize_execution(self, authorization: ExecutionAuthorization) -> PluginRecord:
        """Explicitly authorize a registered plugin for local execution."""
        with self._lock:
            entry = self._entries.get(authorization.plugin_id)
            if entry is None:
                raise PluginNotFoundError(authorization.plugin_id)
            if not entry.compatible:
                raise PluginIncompatibleError(entry.compatibility_reason)
            if entry.state == PluginRegistryState.DISABLED:
                raise PluginUnauthorizedError(
                    f"Cannot authorize disabled plugin {authorization.plugin_id!r}"
                )
            self._verify_authorization_target(authorization)
            entry.authorization = authorization
            entry.authorized = True
            if entry.trust_level == PluginTrustLevel.UNTRUSTED_DISCOVERED:
                entry.trust_level = PluginTrustLevel.TRUSTED_LOCAL
            if entry.adapter is not None and entry.adapter.describe().is_available:
                entry.state = PluginRegistryState.AVAILABLE
            return self._to_record(entry)

    def disable_plugin(self, plugin_id: str) -> PluginRecord:
        with self._lock:
            entry = self._entries.get(plugin_id)
            if entry is None:
                raise PluginNotFoundError(plugin_id)
            entry.state = PluginRegistryState.DISABLED
            entry.trust_level = PluginTrustLevel.DISABLED
            entry.authorized = False
            entry.authorization = None
            return self._to_record(entry)

    def unregister_plugin(self, plugin_id: str) -> None:
        with self._lock:
            if plugin_id not in self._entries:
                raise PluginNotFoundError(plugin_id)
            del self._entries[plugin_id]

    def inspect(self, plugin_id: str) -> PluginRecord:
        with self._lock:
            entry = self._entries.get(plugin_id)
            if entry is None:
                raise PluginNotFoundError(plugin_id)
            return self._to_record(entry)

    def list_plugins(self) -> list[PluginRecord]:
        with self._lock:
            items = [self._to_record(e) for e in self._entries.values()]
        items.sort(key=lambda r: (r.manifest.plugin_id, r.manifest.plugin_version))
        return items

    def get_capabilities(self, plugin_id: str) -> tuple[PluginCapability, ...]:
        rec = self.inspect(plugin_id)
        return rec.manifest.required_capabilities + rec.manifest.optional_capabilities

    def health_check(self, plugin_id: str) -> PluginHealthStatus:
        with self._lock:
            entry = self._entries.get(plugin_id)
            if entry is None:
                raise PluginNotFoundError(plugin_id)
            if entry.state == PluginRegistryState.DISABLED:
                return PluginHealthStatus(
                    plugin_id=plugin_id,
                    healthy=False,
                    state=entry.state,
                    message="Plugin is disabled",
                )
            if not entry.compatible:
                return PluginHealthStatus(
                    plugin_id=plugin_id,
                    healthy=False,
                    state=entry.state,
                    message=entry.compatibility_reason,
                )
            if entry.adapter is None:
                return PluginHealthStatus(
                    plugin_id=plugin_id,
                    healthy=False,
                    state=entry.state,
                    message="Metadata discovered only; no adapter implementation bound",
                )
            desc = entry.adapter.describe()
            healthy = desc.is_available and entry.authorized
            msg = desc.availability_reason
            if desc.is_available and not entry.authorized:
                msg = "Execution not authorized (default-deny)"
            return PluginHealthStatus(
                plugin_id=plugin_id,
                healthy=healthy,
                state=entry.state,
                message=msg,
            )

    def resolve_for_execution(
        self, plugin_id: str
    ) -> tuple[PluginRecord, SolverAdapter, ExecutionAuthorization | None]:
        """Resolve an authorized, compatible plugin adapter, revalidating authorization."""
        with self._lock:
            entry = self._entries.get(plugin_id)
            if entry is None:
                raise PluginNotFoundError(plugin_id)
            if entry.state == PluginRegistryState.DISABLED:
                raise PluginUnauthorizedError(f"Plugin {plugin_id!r} is disabled")
            if not entry.compatible:
                raise PluginIncompatibleError(entry.compatibility_reason)
            if not entry.authorized:
                raise PluginUnauthorizedError(
                    f"Plugin {plugin_id!r} is not authorized for execution (default-deny)"
                )
            if entry.adapter is None:
                raise PluginUnauthorizedError(
                    f"Plugin {plugin_id!r} has no bound adapter implementation"
                )
            if entry.authorization is not None:
                self._verify_authorization_target(entry.authorization)
            return self._to_record(entry), entry.adapter, entry.authorization

    @staticmethod
    def _verify_authorization_target(auth: ExecutionAuthorization) -> None:
        if auth.executable is None:
            return
        if auth.executable.is_symlink():
            raise SecurityError(f"Authorized executable must not be a symlink: {auth.executable}")
        resolved = auth.executable.resolve()
        if not resolved.exists() or not resolved.is_file():
            raise SecurityError(
                f"Authorized executable does not exist or is not a file: {resolved}"
            )
        if auth.expected_executable_sha256 is not None:
            hasher = hashlib.sha256()
            with resolved.open("rb") as handle:
                while chunk := handle.read(65_536):
                    hasher.update(chunk)
            actual = hasher.hexdigest()
            if actual != auth.expected_executable_sha256:
                raise SecurityError(
                    f"Executable SHA-256 mismatch for {resolved}: "
                    f"expected {auth.expected_executable_sha256}, got {actual}"
                )

    @staticmethod
    def _to_record(entry: _PluginEntry) -> PluginRecord:
        return PluginRecord(
            manifest=entry.manifest,
            state=entry.state,
            trust_level=entry.trust_level,
            compatible=entry.compatible,
            compatibility_reason=entry.compatibility_reason,
            authorized=entry.authorized,
            source=entry.source,
        )
