# universal-engineering-simulation-orchestrator v0.3.7

Experimental preview for local use. Manage local simulation runs, worker leases, recovery and evidence collection for supported solvers.

## Try the release

Use Python 3.14 in an activated virtual environment. Start at the root of a fresh source checkout. The commands below target the core example. See the README for additional interfaces and platform requirements.

~~~shell
python -m pip install -e ".[dev]"
ueso runs create examples/synthetic_success.json --run-id demo_1 --json
ueso runs validate demo_1 --json
ueso runs start demo_1 --json
~~~

## Verification

115 passed, one symlink case skipped. The paired wheel selection passed 42 tests. These results come from local Windows verification. They exclude hosted CI for this release. No physical validation or security certification is claimed.

## Operating limits and security

Allow only trusted adapters. Very short leases remain unqualified under load. The Burgers and restricted cavity cases cover specific numerical regimes. Follow the private reporting guidance in SECURITY.md. Remove credentials, local paths and proprietary inputs from reproductions.

## Further work

Extend independent cavity comparisons and lease stress coverage.
