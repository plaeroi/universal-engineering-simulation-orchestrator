# Plugin Development Guide

## 1. Manifest Schema (`*.plugin.json`)

Every plugin declares a JSON manifest conforming to `PLUGIN_MANIFEST_SCHEMA_VERSION = "1.0.0"` and `ADAPTER_API_VERSION = "1.0.0"`:

```json
{
  "plugin_id": "org.example.custom-solver",
  "name": "Example Custom Solver",
  "plugin_version": "1.0.0",
  "manifest_schema_version": "1.0.0",
  "adapter_api_version": "1.0.0",
  "description": "Custom solver adapter",
  "provider": "Example Lab",
  "supported_os": ["windows", "linux"],
  "supported_domains": ["structural"],
  "supported_execution_modes": ["authorized-subprocess"],
  "required_capabilities": ["solver.validate", "solver.execute"],
  "artifact_formats": ["json"]
}
```

## 2. Adapter Implementation

Implement `ueso.adapters.base.SolverAdapter` (`describe`, `validate`, `prepare`, `launch`, `poll`, `cancel`, `collect`, `cleanup`), register the manifest and adapter with `PluginRegistry`, and authorize external execution with `ExecutionAuthorization` before calling `start_run`.

## 3. Validation & Local Testing

```bash
ueso plugins validate path/to/sample.plugin.json --json
ueso plugins list --plugin-dir path/to/plugins --json
ueso plugins capabilities org.ueso.synthetic --json
```
