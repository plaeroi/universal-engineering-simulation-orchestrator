# External Solver Integration Guide

## Built-in Reference Plugins (Tested)
- `org.ueso.synthetic`: Built-in deterministic synthetic adapter (`auto_authorize=True`, `synthetic=True`).
- `org.ueso.reference-mock`: Built-in deterministic mock solver fixture (`auto_authorize=True`, `synthetic=True`).
- `org.ueso.local-process`: Restricted local process adapter (default-deny until administrator allowlist is configured).
- `org.ueso.generic-process`: Generic external process bridge (tested with Python subprocess; default-deny until `ExecutionAuthorization` is registered).

## Optional Solver Bridge Contracts (Not Executed Against Live Commercial/External Binaries)
- `org.ueso.openfoam` (`OpenFOAMBridge`): Validates `case_dir` parameter and requires `ExecutionAuthorization`. **Not tested against a live OpenFOAM installation** (OpenFOAM is not installed in the verification environment).
- `org.ueso.su2` (`SU2Bridge`): Validates `.cfg` `config_file` parameter and requires `ExecutionAuthorization`. **Not tested against a live SU2 installation** (SU2 is not installed in the verification environment).
- Ecosystem contracts (`src/ueso/interop.py`): Versioned boundary contracts for Engineering Workflow Engine, Intelligent Compute Dispatcher, Artifact Bridge, and EVVE (verified with local mock objects only).
