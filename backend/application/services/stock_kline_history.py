"""Application query service for cursor-based market K-line history.

The same bounded read contract serves stocks, convertible bonds and indices.
Provider selection and initial synchronization remain asset-specific; this
service only reads persisted bars and applies the asset's established
aggregation/legacy-bar policy.
"""
from __future__ import annotations

from collections.abc import Callable

import pandas as pd

from application.ports.stock_bars import MarketBarHistoryRepository


class MarketKlineHistoryService:
    """Read bounded local history pages; pagination never triggers network fetches."""

    def __init__(
        self,
        repository: MarketBarHistoryRepository,
        resample_minute: Callable[[pd.DataFrame, int], pd.DataFrame],
        resample_weekly: Callable[[pd.DataFrame], pd.DataFrame],
        *,
        asset: str = "stock",
        merge_native_aggregates: bool = False,
        weekly_cursor_mode: str = "exclude_week",
        minute_source_limit: int = 20000,
        daily_source_limit: int = 10000,
    ):
        if asset not in {"stock", "bond", "index"}:
            raise ValueError(f"不支持的行情资产类型：{asset}")
        if weekly_cursor_mode not in {"exclude_week", "before_day"}:
            raise ValueError(f"不支持的周线游标模式：{weekly_cursor_mode}")
        self.repository = repository
        self.resample_minute = resample_minute
        self.resample_weekly = resample_weekly
        self.asset = asset
        self.merge_native_aggregates = bool(merge_native_aggregates)
        self.weekly_cursor_mode = weekly_cursor_mode
        self.minute_source_limit = max(1, int(minute_source_limit))
        self.daily_source_limit = max(1, int(daily_source_limit))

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
                self.asset, symbol, before_text, limit + 1,
            )
        elif period == "weekly":
            weekly_before = before_text
            if before_text and self.weekly_cursor_mode == "exclude_week":
                cursor_day = pd.Timestamp(before_text)
                week_start = (
                    cursor_day - pd.Timedelta(days=cursor_day.dayofweek)
                ).normalize()
                weekly_before = week_start.strftime("%Y-%m-%d")
            daily = self.repository.load_daily_page(
                self.asset, symbol, weekly_before,
                min(self.daily_source_limit, (limit + 3) * 7 + 10),
            )
            rows = self.resample_weekly(daily) if not daily.empty else daily
            if (before_text and self.weekly_cursor_mode == "before_day"
                    and not rows.empty):
                rows = rows[rows["date"] < pd.Timestamp(before_text)]
            rows = rows.tail(limit + 1).reset_index(drop=True)
        elif period in ("1", "5"):
            rows = self.repository.load_minute_page(
                self.asset, symbol, period, before_text, limit + 1,
            )
        elif period in ("15", "30", "60"):
            factor = int(period) // 5
            # Preserve the V1 query order for bonds: native-period bars are
            # read first, then the 5m source window is aggregated and overlaid.
            native = (
                self.repository.load_minute_page(
                    self.asset, symbol, period, before_text, limit + 1,
                )
                if self.merge_native_aggregates else pd.DataFrame()
            )
            base = self.repository.load_minute_page(
                self.asset, symbol, "5", before_text,
                min(self.minute_source_limit, (limit + 3) * factor),
                inclusive=bool(before_text),
            )
            derived = (
                self.resample_minute(base, int(period))
                if not base.empty else base
            )
            if before_text and not derived.empty:
                derived = derived[
                    derived["datetime"] < pd.Timestamp(before_text)
                ]
            if self.merge_native_aggregates:
                if native.empty:
                    rows = derived
                elif derived.empty:
                    rows = native
                else:
                    rows = pd.concat(
                        [
                            native[~native["datetime"].isin(derived["datetime"])],
                            derived,
                        ],
                        ignore_index=True,
                    ).sort_values("datetime").drop_duplicates(
                        "datetime", keep="last"
                    )
            else:
                rows = derived
            rows = rows.tail(limit + 1).reset_index(drop=True)
        else:
            label = {"stock": "正股", "bond": "转债", "index": "指数"}[self.asset]
            raise ValueError(f"不支持的{label}K线周期：{period}")

        has_more = len(rows) > limit
        return rows.tail(limit).reset_index(drop=True), has_more


class StockKlineHistoryService(MarketKlineHistoryService):
    """Backward-compatible stock-specific Application service."""

    def __init__(self, repository, resample_minute, resample_weekly):
        super().__init__(
            repository, resample_minute, resample_weekly, asset="stock",
        )


__all__ = ["MarketKlineHistoryService", "StockKlineHistoryService"]
