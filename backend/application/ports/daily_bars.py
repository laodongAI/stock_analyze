"""Persistence port for incremental daily stock-bar synchronization."""
from __future__ import annotations

from typing import Protocol, runtime_checkable

import pandas as pd


@runtime_checkable
class DailyBarRepository(Protocol):
    def load_daily_page(
        self, asset: str, code: str, before: str | None = None,
        limit: int = 501, inclusive: bool = False,
    ) -> pd.DataFrame: ...

    def merge_daily(self, asset: str, code: str, frame: pd.DataFrame) -> None: ...

    def last_trading_day(self): ...

    def load_universe(self) -> pd.DataFrame | None: ...


__all__ = ["DailyBarRepository"]
