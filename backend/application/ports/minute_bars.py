"""Persistence port for application-level minute-bar synchronization."""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Protocol, runtime_checkable

import pandas as pd


@runtime_checkable
class MinuteBarRepository(Protocol):
    """Only the minute-bar and trading-calendar operations required by sync use cases."""

    def ttl(self, key: str, seconds: float, fn: Any, force: bool = False) -> Any: ...
    def load_minute(self, asset: str, code: str, period: str) -> pd.DataFrame: ...
    def load_minute_page(
        self, asset: str, code: str, period: str, before: str | None = None,
        limit: int = 501, inclusive: bool = False,
    ) -> pd.DataFrame: ...
    def merge_minute(
        self, asset: str, code: str, period: str, frame: pd.DataFrame,
        volume_metadata: dict | None = None,
    ) -> Any: ...
    def is_trading_time(self, now: datetime | None = None) -> bool: ...
    def is_trading_day(self, day: date) -> bool: ...
    def last_trading_day(self, now: datetime | None = None) -> date: ...


__all__ = ["MinuteBarRepository"]
