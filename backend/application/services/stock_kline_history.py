"""Application query service for cursor-based stock K-line history."""
from __future__ import annotations

from collections.abc import Callable

import pandas as pd

from application.ports.stock_bars import StockBarRepository


class StockKlineHistoryService:
    """Read bounded local history pages; pagination never triggers network fetches."""

    def __init__(
        self,
        repository: StockBarRepository,
        resample_minute: Callable[[pd.DataFrame, int], pd.DataFrame],
        resample_weekly: Callable[[pd.DataFrame], pd.DataFrame],
    ):
        self.repository = repository
        self.resample_minute = resample_minute
        self.resample_weekly = resample_weekly

    def fetch_page(
        self, symbol: str, period: str,
        before: pd.Timestamp | None = None, limit: int = 500,
    ) -> tuple[pd.DataFrame, bool]:
        limit = max(1, min(int(limit), 1000))
        before_text = None
        if before is not None:
            stamp = pd.Timestamp(before)
            before_text = (
                stamp.strftime("%Y-%m-%d")
                if period in ("daily", "weekly")
                else stamp.strftime("%Y-%m-%d %H:%M:%S")
            )
        if period == "daily":
            rows = self.repository.load_daily_page(
                "stock", symbol, before_text, limit + 1,
            )
        elif period == "weekly":
            weekly_before = None
            if before_text:
                cursor_day = pd.Timestamp(before_text)
                week_start = (
                    cursor_day - pd.Timedelta(days=cursor_day.dayofweek)
                ).normalize()
                weekly_before = week_start.strftime("%Y-%m-%d")
            daily = self.repository.load_daily_page(
                "stock", symbol, weekly_before,
                min(10000, (limit + 3) * 7 + 10),
            )
            rows = self.resample_weekly(daily) if not daily.empty else daily
            rows = rows.tail(limit + 1).reset_index(drop=True)
        elif period in ("1", "5"):
            rows = self.repository.load_minute_page(
                "stock", symbol, period, before_text, limit + 1,
            )
        elif period in ("15", "30", "60"):
            factor = int(period) // 5
            base = self.repository.load_minute_page(
                "stock", symbol, "5", before_text,
                min(20000, (limit + 3) * factor), inclusive=bool(before_text),
            )
            rows = self.resample_minute(base, int(period)) if not base.empty else base
            if before_text and not rows.empty:
                rows = rows[rows["datetime"] < pd.Timestamp(before_text)]
            rows = rows.tail(limit + 1).reset_index(drop=True)
        else:
            raise ValueError(f"不支持的正股K线周期：{period}")
        has_more = len(rows) > limit
        return rows.tail(limit).reset_index(drop=True), has_more


__all__ = ["StockKlineHistoryService"]
