"""Infrastructure adapter for the Application daily-bar synchronization port."""
from __future__ import annotations

from datetime import date
from typing import Callable

import pandas as pd

from infrastructure.persistence.repositories.v1_market_bars import (
    SQLiteV1MarketBarRepository,
)
from infrastructure.persistence.repositories.v1_universe import (
    SQLiteV1UniverseRepository,
)


class V1DailyBarRepositoryAdapter:
    def __init__(
        self,
        market_bars: SQLiteV1MarketBarRepository,
        universe: SQLiteV1UniverseRepository,
        last_trading_day: Callable[[], date],
    ):
        self.market_bars = market_bars
        self.universe = universe
        self._last_trading_day = last_trading_day

    def load_daily_page(
        self, asset: str, code: str, before: str | None = None,
        limit: int = 501, inclusive: bool = False,
    ) -> pd.DataFrame:
        return self.market_bars.load_daily_page(
            asset, code, before, limit, inclusive,
        )

    def merge_daily(self, asset: str, code: str, frame: pd.DataFrame) -> None:
        return self.market_bars.merge_daily(asset, code, frame)

    def last_trading_day(self) -> date:
        return self._last_trading_day()

    def load_universe(self) -> pd.DataFrame:
        return self.universe.load_universe()


__all__ = ["V1DailyBarRepositoryAdapter"]
