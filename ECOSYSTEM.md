# Engineering projects

Each project runs independently within its documented scope. The links below identify companion projects under the same account. Some may become available later in the release sequence.

| Project | Purpose |
|---|---|
| [MCP](https://github.com/plaeroi/open-engineering-mcp) | Connect local engineering tools to MCP clients with explicit approval for supported operations. |
| [ESL](https://github.com/plaeroi/engineering-semantic-layer) | Check physical dimensions, convert engineering quantities and transform coordinates with provenance. |
| [EWE](https://github.com/plaeroi/engineering-workflow-engine) | Build typed engineering workflows, validate dependencies and track execution failures in a local DAG runtime. |
| [UEAB](https://github.com/plaeroi/universal-engineering-artifact-bridge) | Exchange meshes and engineering artifacts with checksums, manifests and format-specific validation. |
| [ICD](https://github.com/plaeroi/intelligent-compute-dispatcher) | Schedule trusted local workloads with resource admission, persistent job state, retries and cancellation. |
| [EVVE](https://github.com/plaeroi/engineering-verification-validation-engine) | Evaluate analytical references, convergence, uncertainty and scientific acceptance criteria with traceable evidence. |
| [UESO](https://github.com/plaeroi/universal-engineering-simulation-orchestrator) | Manage local simulation runs, worker leases, recovery and evidence collection for supported solvers. |
| [UEDTP](https://github.com/plaeroi/universal-engineering-digital-twin-platform) | Replay synthetic observations and estimate thermal, mechanical and electrical model states in a local digital twin. |
| [UEOS](https://github.com/plaeroi/universal-engineering-optimization-studio) | Run constrained and multi-objective optimization studies with evaluation budgets, checkpoints and Pareto analysis. |
| [UEMW](https://github.com/plaeroi/universal-engineering-multiphysics-workbench) | Explore diffusion, laminar flow, bar and beam mechanics and one-way thermal coupling in a local workbench. |

## Verified local workflow

    EWE workflow → ICD admission → UESO simulation → UEAB artifacts → EVVE decision
         ↑                                                              |
         └────────── scientific rejection returns to the workflow ────────┘

The paired test selection covered successful runs, rejection, artifact tampering, recovery and numerical cases. The 42 checks were a mix of component and integration tests. See UESO's standalone and paired installation instructions for compatible local builds. Installing the core package alone does not install other repositories.

ESL provides an optional length and unit check for EWE. Five paired checks ran with that provider. MCP has its own local approval and conversion demonstrations. It does not grant automatic execution access to the other projects.

## Demonstrations and limits

The UEOS to EWE study and UEMW to UEDTP thermal transfer were exercised in separate workspace demonstrations. They are not installed connectors. Synthetic observations, analytical comparisons and numerical benchmarks do not establish physical validation. Evaluate errors and assumptions for the intended operating range before using any results.
