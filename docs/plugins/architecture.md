# UESO v0.3.0 Plugin Architecture

## Overview

UESO v0.3.0 extends the orchestration core with a modular, default-deny plugin layer (`src/ueso/plugins/`):

1. **Versioned Manifests (`ueso.plugins.contracts.PluginManifest`)**: Schema `1.0.0`, strict SemVer `plugin_version` and `adapter_api_version` (`1.0.0`), namespaced `plugin_id` (`^[a-z0-9]+(\.[a-z0-9-]+)+$`), declared `PluginCapability` sets, and `PluginTrustLevel`.
2. **Read-Only Discovery (`ueso.plugins.discovery`)**: Scans configured directories for `*.plugin.json` / `manifest.json` using strict JSON parsing without importing or executing any code. Discovered manifests are downgraded to `UNTRUSTED_DISCOVERED`.
3. **Thread-Safe Registry (`ueso.plugins.registry.PluginRegistry`)**: Manages `PluginRegistryState` (`DISCOVERED`, `VALIDATED`, `INCOMPATIBLE`, `DISABLED`, `AVAILABLE`, `UNAVAILABLE`, `FAILED`), SemVer API compatibility negotiation, duplicate-ID conflict rejection, and health diagnostics.
4. **Default-Deny Authorization (`ExecutionAuthorization`)**: External plugins and bridges cannot execute without an explicit `ExecutionAuthorization` record; canonical paths and optional SHA-256 executable digests are revalidated immediately before execution.
5. **Persistence (`ueso.persistence.RunStore`, schema v4)**: Persists `plugin_manifests`, `plugin_authorizations`, and `run_plugin_bindings` while preserving all v0.1.0–v0.2.2 fencing, lease, heartbeat, and crash-recovery guarantees.
