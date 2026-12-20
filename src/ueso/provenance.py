"""Execution provenance recording without secret or full-environment capture."""

from __future__ import annotations

import platform
import uuid

from ueso.contracts import (
    ArtifactManifest,
    ProvenanceRecord,
    RunStatus,
    SimulationRunSpec,
)


def build_provenance_record(
    *,
    ueso_version: str,
    run_id: str,
    attempt_number: int,
    spec: SimulationRunSpec,
    adapter_name: str,
    adapter_version: str,
    output_manifest: tuple[ArtifactManifest, ...],
    started_at: str,
    finished_at: str | None,
    terminal_status: RunStatus,
    synthetic: bool,
) -> ProvenanceRecord:
    """Create an immutable ProvenanceRecord using safe runtime metadata only."""
    return ProvenanceRecord(
        provenance_id=f"prov_{uuid.uuid4().hex[:16]}",
        run_id=run_id,
        attempt_number=attempt_number,
        ueso_version=ueso_version,
        spec_digest=spec.compute_digest(),
        adapter_name=adapter_name,
        adapter_version=adapter_version,
        input_manifest=spec.inputs,
        output_manifest=output_manifest,
        started_at=started_at,
        finished_at=finished_at,
        terminal_status=terminal_status,
        runtime_platform=f"{platform.system()} {platform.release()} ({platform.machine()})",
        python_version=platform.python_version(),
        synthetic=synthetic,
    )
