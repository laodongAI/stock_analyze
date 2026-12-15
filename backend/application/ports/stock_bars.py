"""Persistence port for cursor-based stock, bond and index K-line history."""
from __future__ import annotations

from typing import Protocol, runtime_checkable

import pandas as pd


@runtime_checkable
class MarketBarHistoryRepository(Protocol):
    """Read bounded persisted bars for a specific asset and symbol."""

    def load_daily_page(
        self, asset: str, code: str, before: str | None = None,
        limit: int = 501, inclusive: bool = False,
    ) -> pd.DataFrame: ...

    def load_minute_page(
        self, asset: str, code: str, period: str, before: str | None = None,
        limit: int = 501, inclusive: bool = False,
    ) -> pd.DataFrame: ...


# Historical type name retained for callers that still import the stock port.
StockBarRepository = MarketBarHistoryRepository


__all__ = ["MarketBarHistoryRepository", "StockBarRepository"]
