"""Adapter registry for discovering and resolving solver adapters."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ueso.adapters.local_process import RestrictedLocalProcessAdapter
from ueso.adapters.synthetic import DeterministicSyntheticAdapter
from ueso.errors import UnsupportedAdapterError

if TYPE_CHECKING:
    from ueso.adapters.base import SolverAdapter
    from ueso.contracts import SolverAdapterDescriptor


class AdapterRegistry:
    """Registry mapping adapter names to SolverAdapter instances."""

    def __init__(self, *, include_defaults: bool = True) -> None:
        self._adapters: dict[str, SolverAdapter] = {}
        if include_defaults:
            self.register(DeterministicSyntheticAdapter())
            self.register(RestrictedLocalProcessAdapter())

    def register(self, adapter: SolverAdapter) -> None:
        desc = adapter.describe()
        self._adapters[desc.name] = adapter

    def get(self, name: str) -> SolverAdapter:
        adapter = self._adapters.get(name)
        if adapter is None:
            raise UnsupportedAdapterError(f"Unknown adapter: {name!r}")
        return adapter

    def list_descriptors(self) -> list[SolverAdapterDescriptor]:
        return [adapter.describe() for adapter in self._adapters.values()]
