"""Infrastructure adapter for the Application cursor-based stock-bar port."""
from __future__ import annotations

import pandas as pd

from infrastructure.persistence.repositories.v1_market_bars import (
    SQLiteV1MarketBarRepository,
)


class V1StockBarRepositoryAdapter:
    def __init__(self, market_bars: SQLiteV1MarketBarRepository):
        self.market_bars = market_bars

    def load_daily_page(
        self, asset: str, code: str, before: str | None = None,
        limit: int = 501, inclusive: bool = False,
    ) -> pd.DataFrame:
        return self.market_bars.load_daily_page(
            asset, code, before, limit, inclusive,
        )

    def load_minute_page(
        self, asset: str, code: str, period: str, before: str | None = None,
        limit: int = 501, inclusive: bool = False,
    ) -> pd.DataFrame:
        return self.market_bars.load_minute_page(
            asset, code, period, before, limit, inclusive,
        )


__all__ = ["V1StockBarRepositoryAdapter"]
