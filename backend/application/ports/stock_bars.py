"""Persistence port for local stock K-line history pagination."""
from __future__ import annotations

from typing import Protocol, runtime_checkable

import pandas as pd


@runtime_checkable
class StockBarRepository(Protocol):
    def load_daily_page(
        self, asset: str, code: str, before: str | None = None,
        limit: int = 501, inclusive: bool = False,
    ) -> pd.DataFrame: ...

    def load_minute_page(
        self, asset: str, code: str, period: str, before: str | None = None,
        limit: int = 501, inclusive: bool = False,
    ) -> pd.DataFrame: ...


__all__ = ["StockBarRepository"]
