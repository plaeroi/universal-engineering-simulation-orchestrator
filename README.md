# Universal Engineering Simulation Orchestrator (UESO)

Teams coordinating local simulation runs can start with this **experimental preview**. Manage local simulation runs, worker leases, recovery and evidence collection for supported solvers.

[Release notes](RELEASE_NOTES.md) · [Wider ecosystem and tested integrations](ECOSYSTEM.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Apache-2.0 license](LICENSE)

## First run and checks

From a clean checkout with Python 3.14 in an activated virtual environment, run the following commands. Use a fresh working directory for examples that write results.

~~~shell
python -m pip install -e ".[dev]"
ueso runs create examples/synthetic_success.json --run-id demo_1 --json
ueso runs validate demo_1 --json
ueso runs start demo_1 --json
python -m pytest -q
~~~

Allow only trusted adapters. Very short leases remain unqualified under load. The Burgers and restricted cavity cases cover specific numerical regimes.

**UESO v0.3.7** is a local-first orchestration layer for engineering simulation software.
It supervises simulation execution through explicit, versioned plugin & adapter contracts with cross-process SQLite leases, monotonic fencing tokens, heartbeats, default-deny execution authorization, and bounded local crash recovery.

## Quick Start

```bash
pip install -e .
ueso doctor --concurrency --json
ueso plugins list --json
ueso solvers list --json
ueso adapters list --json
ueso runs create examples/synthetic_success.json --run-id demo_1 --json
ueso runs validate demo_1 --json
ueso runs start demo_1 --json
ueso runs ownership demo_1 --json
ueso runs artifacts demo_1 --json
ueso runs events demo_1 --json
ueso workers list --json
```

## Standalone and paired verification

Use a new Python 3.14 virtual environment from this repository root. For standalone checks run `python -m pip install -e ".[dev]"` and `python -m pytest -q -rs`. Optional integration skips are expected. The ecosystem extra supplies NumPy and Pydantic only.

For paired tests create a second clean environment. Set the paths below to reviewed checkouts. Use EWE 0.5.0 with BoundExternalRegistry, ICD 0.1.0rc1 with icd.admission, UEAB 0.8.0 and EVVE 0.6.0. Package versions alone cannot identify the required local patches.

```powershell
python -m pip install -e ".[dev,ecosystem]" -e "$env:EWE_ROOT" -e "$env:ICD_ROOT" -e "$env:UEAB_ROOT" -e "$env:EVVE_ROOT"
python -m pip check
python -c "from ewe.registry.external import BoundExternalRegistry; import icd.admission, ueab, evve"
python -m pytest -q -rs tests/test_integrations_v31.py tests/test_burgers_scientific_v35.py tests/test_cavity_2d_v37.py tests/test_numerical_audit_v36.py tests/test_crash_recovery_v34.py
```

Require both five-component workflows to execute. A skipped workflow is unqualified. See [scheduler recovery](docs/local-scheduler-and-workflow.md) for manual holds after losing scheduler state.

## Documentation

- [Plugin Architecture](docs/plugins/architecture.md)
- [Plugin Development Guide](docs/plugins/development-guide.md)
- [Solver Integration Guide](docs/plugins/solver-integration.md)
- [Plugin Security Model](docs/plugins/security-model.md)
- [v0.3.0 Release Audit](docs/audits/v0.3.0-plugin-architecture.md)
- [v0.2.2 Release Qualification](docs/audits/v0.2.2-release-qualification.md)
- [v0.2.0 Independent Verification](docs/audits/v0.2.0-independent-verification.md)
- [v0.1.0 Reliability & Security Audit](docs/audits/v0.1.0-reliability-security-audit.md)
- [Cross-Process Ownership](docs/cross-process-ownership.md)
- [Leases and Fencing](docs/leases-and-fencing.md)
- [Heartbeat Policy](docs/heartbeat-policy.md)
- [Crash Recovery v0.2.0](docs/crash-recovery-v2.md)
- [Process Identity](docs/process-identity.md)
- [Adapter Security](docs/adapter-security.md)
- [Database Migrations](docs/database-migrations.md)
- [Concurrency Testing](docs/concurrency-testing.md)
- [Architecture](docs/architecture.md)
- [Run Lifecycle](docs/run-lifecycle.md)
- [Adapter Contract](docs/adapter-contract.md)
- [Scientific Limitations](docs/scientific-limitations.md)
- [Roadmap](docs/roadmap.md)
- [Changelog](CHANGELOG.md)

## License

Apache-2.0 — see [LICENSE](LICENSE).

## Public preview

Experimental local release. Release checks used Windows with Python 3.14. Other platforms depend on the tested configurations for each component. Use trusted local adapters. The paired workflow requires separately installed sibling projects. Very short leases under load are unqualified.

After installing development dependencies, run `python -m pytest` from the repository root. See [license](LICENSE), [contributing](CONTRIBUTING.md) and [security reporting](SECURITY.md).
