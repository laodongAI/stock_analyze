"""Persistence port for the V1 convertible-bond universe."""
from __future__ import annotations

from typing import Protocol, runtime_checkable

import pandas as pd


@runtime_checkable
class UniverseRepository(Protocol):
    def fetched_today(self, key: str) -> bool: ...
    def mark_fetched(self, key: str) -> None: ...
    def upsert_universe(self, rows: list[tuple], snapshot_date: str) -> None: ...
    def load_universe(self) -> pd.DataFrame: ...
    def load_snapshot_as_of(self, as_of: str) -> dict | None: ...


__all__ = ["UniverseRepository"]
