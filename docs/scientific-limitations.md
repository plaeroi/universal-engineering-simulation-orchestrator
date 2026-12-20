# Scientific Limitations

1. **Orchestration vs. Scientific Validity**: `RunStatus.SUCCEEDED` indicates only that the adapter finished execution and UESO registered the declared artifacts. It does **not** certify physical accuracy, numerical convergence, or scientific validity (which belongs to EVVE).
2. **External Solver Side Effects**: SQLite fencing tokens protect UESO state and artifact registration; they cannot guarantee exactly-once execution of an external solver process that ignores UESO.
3. **Synthetic Adapter**: The built-in `synthetic` adapter does not run a physical solver; all outputs are deterministic test fixtures explicitly labeled `"synthetic": true`.
4. **Process Cleanup**: On Windows and POSIX, terminating a process or process group cannot guarantee cleanup of every detached grandchild process in all OS configurations.
