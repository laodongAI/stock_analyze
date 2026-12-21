"""Application query service for the V1 convertible-bond universe."""
from __future__ import annotations

from typing import Any, Protocol

import pandas as pd


class BondUniverseRepository(Protocol):
    def load_universe(self) -> pd.DataFrame: ...
    def load_snapshot_as_of(self, as_of: str) -> dict | None: ...


class BondUniverseQueryService:
    def __init__(self, repository: BondUniverseRepository) -> None:
        self._repository = repository

    def load(self) -> pd.DataFrame:
        return self._repository.load_universe()

    def snapshot_as_of(self, as_of: str) -> dict | None:
        """Return an observed membership snapshot; never backfill from current rows."""
        return self._repository.load_snapshot_as_of(as_of)


__all__ = ["BondUniverseQueryService"]
