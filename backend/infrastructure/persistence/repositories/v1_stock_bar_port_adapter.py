"""Infrastructure adapter for the Application cursor-based market-bar port."""
from __future__ import annotations

from collections.abc import Callable

import pandas as pd

from infrastructure.persistence.repositories.v1_market_bars import (
    SQLiteV1MarketBarRepository,
)


class V1StockBarRepositoryAdapter:
    """Adapt V1 bar storage, with optional legacy Store call-through seams."""

    def __init__(
        self,
        market_bars: SQLiteV1MarketBarRepository,
        *,
        load_daily_page: Callable | None = None,
        load_minute_page: Callable | None = None,
    ):
        self.market_bars = market_bars
        self._load_daily_page = load_daily_page or market_bars.load_daily_page
        self._load_minute_page = load_minute_page or market_bars.load_minute_page

    def load_daily_page(
        self, asset: str, code: str, before: str | None = None,
        limit: int = 501, inclusive: bool = False,
    ) -> pd.DataFrame:
        if inclusive:
            return self._load_daily_page(
                asset, code, before, limit, inclusive=True,
            )
        return self._load_daily_page(asset, code, before, limit)

    def load_minute_page(
        self, asset: str, code: str, period: str, before: str | None = None,
        limit: int = 501, inclusive: bool = False,
    ) -> pd.DataFrame:
        if inclusive:
            return self._load_minute_page(
                asset, code, period, before, limit, inclusive=True,
            )
        return self._load_minute_page(asset, code, period, before, limit)


__all__ = ["V1StockBarRepositoryAdapter"]
