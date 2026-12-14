"""Infrastructure adapter implementing the minute-sync port over V1 storage."""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Callable

import pandas as pd

from infrastructure.persistence.repositories.v1_market_bars import (
    SQLiteV1MarketBarRepository,
)


class V1MinuteBarRepositoryAdapter:
    """Compose the V1 market-bar repository with cache and calendar policies."""

    def __init__(
        self,
        market_bars: SQLiteV1MarketBarRepository,
        ttl: Callable[..., Any],
        is_trading_time: Callable[[datetime | None], bool],
        is_trading_day: Callable[[date], bool],
        last_trading_day: Callable[[datetime | None], date],
    ):
        self.market_bars = market_bars
        self._ttl = ttl
        self._is_trading_time = is_trading_time
        self._is_trading_day = is_trading_day
        self._last_trading_day = last_trading_day

    def ttl(self, key: str, seconds: float, fn: Any, force: bool = False) -> Any:
        return self._ttl(key, seconds, fn, force=force)

    def load_minute(self, asset: str, code: str, period: str) -> pd.DataFrame:
        return self.market_bars.load_minute(asset, code, period)

    def load_minute_page(
        self, asset: str, code: str, period: str, before: str | None = None,
        limit: int = 501, inclusive: bool = False,
    ) -> pd.DataFrame:
        return self.market_bars.load_minute_page(
            asset, code, period, before, limit, inclusive,
        )

    def merge_minute(
        self, asset: str, code: str, period: str, frame: pd.DataFrame,
        volume_metadata: dict | None = None,
    ) -> Any:
        return self.market_bars.merge_minute(
            asset, code, period, frame, volume_metadata,
        )

    def is_trading_time(self, now: datetime | None = None) -> bool:
        return self._is_trading_time(now)

    def is_trading_day(self, day: date) -> bool:
        return self._is_trading_day(day)

    def last_trading_day(self, now: datetime | None = None) -> date:
        return self._last_trading_day(now)


__all__ = ["V1MinuteBarRepositoryAdapter"]
