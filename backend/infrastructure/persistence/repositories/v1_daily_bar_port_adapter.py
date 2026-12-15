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
        *,
        load_daily_page: Callable | None = None,
        merge_daily: Callable | None = None,
    ):
        self.market_bars = market_bars
        self.universe = universe
        self._last_trading_day = last_trading_day
        self._load_daily_page = load_daily_page or market_bars.load_daily_page
        self._merge_daily = merge_daily or market_bars.merge_daily

    def load_daily_page(
        self, asset: str, code: str, before: str | None = None,
        limit: int = 501, inclusive: bool = False,
    ) -> pd.DataFrame:
        if inclusive:
            return self._load_daily_page(
                asset, code, before, limit, inclusive=True,
            )
        return self._load_daily_page(asset, code, before, limit)

    def merge_daily(self, asset: str, code: str, frame: pd.DataFrame) -> None:
        return self._merge_daily(asset, code, frame)

    def last_trading_day(self) -> date:
        return self._last_trading_day()

    def load_universe(self) -> pd.DataFrame:
        return self.universe.load_universe()


__all__ = ["V1DailyBarRepositoryAdapter"]
