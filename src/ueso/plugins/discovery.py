"""Read-only, filesystem-safe plugin manifest discovery (never executes plugin code)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ueso.errors import SecurityError, ValidationError
from ueso.plugins.contracts import PluginManifest, PluginTrustLevel
from ueso.security import load_strict_json_file

if TYPE_CHECKING:
    from pathlib import Path

MAX_MANIFEST_BYTES = 262_144  # 256 KiB


def load_plugin_manifest_file(manifest_path: Path) -> PluginManifest:
    """Strictly load and validate a plugin manifest JSON file without importing any code."""
    if manifest_path.is_symlink():
        raise SecurityError(f"Refusing to read symlinked plugin manifest: {manifest_path}")
    resolved = manifest_path.resolve()
    raw = load_strict_json_file(resolved, max_bytes=MAX_MANIFEST_BYTES)
    manifest = PluginManifest.from_dict(raw)
    # Discovered manifests from disk always start as UNTRUSTED_DISCOVERED or DISABLED.
    if manifest.trust_level in (PluginTrustLevel.BUILTIN, PluginTrustLevel.TRUSTED_LOCAL):
        return PluginManifest(
            **{
                **{
                    f: getattr(manifest, f)
                    for f in (
                        "plugin_id",
                        "name",
                        "plugin_version",
                        "manifest_schema_version",
                        "adapter_api_version",
                        "description",
                        "provider",
                        "supported_os",
                        "supported_domains",
                        "supported_execution_modes",
                        "required_capabilities",
                        "optional_capabilities",
                        "input_contract_version",
                        "output_contract_version",
                        "artifact_formats",
                        "config_schema_version",
                        "documentation_url",
                        "license_id",
                        "external_solver_name",
                        "external_solver_version_req",
                        "capability_limitations",
                    )
                },
                "trust_level": PluginTrustLevel.UNTRUSTED_DISCOVERED,
            }
        )
    return manifest


def discover_manifests_in_dir(plugin_dir: Path) -> list[tuple[Path, PluginManifest]]:
    """Deterministically discover *.plugin.json / manifest.json files in plugin_dir.

    Never executes or imports plugin code. Rejects symlink escapes and path traversal.
    """
    if not plugin_dir.exists():
        return []
    if plugin_dir.is_symlink():
        raise SecurityError(f"Refusing to scan symlinked plugin directory: {plugin_dir}")
    if not plugin_dir.is_dir():
        raise ValidationError(f"Plugin discovery path is not a directory: {plugin_dir}")

    base_resolved = plugin_dir.resolve()
    candidates: list[Path] = []
    for entry in sorted(base_resolved.iterdir(), key=lambda p: p.name):
        if entry.is_symlink():
            raise SecurityError(f"Symlink entry rejected in plugin directory: {entry}")
        if entry.is_file() and (
            entry.name.endswith(".plugin.json") or entry.name == "manifest.json"
        ):
            candidates.append(entry)
        elif entry.is_dir():
            sub_manifest = entry / "manifest.json"
            if sub_manifest.exists():
                if sub_manifest.is_symlink():
                    raise SecurityError(f"Symlink manifest rejected: {sub_manifest}")
                if not sub_manifest.resolve().is_relative_to(base_resolved):
                    raise SecurityError(f"Manifest path escapes plugin directory: {sub_manifest}")
                candidates.append(sub_manifest)

    discovered: list[tuple[Path, PluginManifest]] = []
    seen_paths: set[Path] = set()
    for path in sorted(candidates, key=lambda p: str(p)):
        canon = path.resolve()
        if canon in seen_paths:
            continue
        seen_paths.add(canon)
        manifest = load_plugin_manifest_file(canon)
        discovered.append((canon, manifest))

    discovered.sort(key=lambda item: (item[1].plugin_id, item[1].plugin_version, str(item[0])))
    return discovered
