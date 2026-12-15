"""Application query service for the V1 convertible-bond universe."""
from __future__ import annotations

from typing import Any, Protocol

import pandas as pd


class BondUniverseRepository(Protocol):
    def load_universe(self) -> pd.DataFrame: ...


class BondUniverseQueryService:
    def __init__(self, repository: BondUniverseRepository) -> None:
        self._repository = repository

    def load(self) -> pd.DataFrame:
        return self._repository.load_universe()


__all__ = ["BondUniverseQueryService"]
