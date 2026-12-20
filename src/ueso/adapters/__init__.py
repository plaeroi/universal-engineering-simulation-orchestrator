"""UESO solver adapters package."""

from ueso.adapters.base import (
    CollectedArtifactSpec,
    PollResult,
    RunContext,
    RunHandle,
    SolverAdapter,
)
from ueso.adapters.local_process import AllowedCommandTemplate, RestrictedLocalProcessAdapter
from ueso.adapters.registry import AdapterRegistry
from ueso.adapters.synthetic import DeterministicSyntheticAdapter

__all__ = [
    "AdapterRegistry",
    "AllowedCommandTemplate",
    "CollectedArtifactSpec",
    "DeterministicSyntheticAdapter",
    "PollResult",
    "RestrictedLocalProcessAdapter",
    "RunContext",
    "RunHandle",
    "SolverAdapter",
]
