"""Port for cached daily market-history frames."""
from __future__ import annotations

from typing import Protocol, runtime_checkable

import pandas as pd


@runtime_checkable
class DailyHistoryCache(Protocol):
    def load(self, namespace: str, *parts: str) -> pd.DataFrame | None: ...
    def save(
        self, namespace: str, frame: pd.DataFrame, *parts: str,
    ) -> None: ...


__all__ = ["DailyHistoryCache"]
