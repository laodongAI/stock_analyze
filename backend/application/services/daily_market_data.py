"""Application use cases for cached and fallback daily market history."""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import pandas as pd

from application.ports.daily_history_cache import DailyHistoryCache


class DailyMarketDataService:
    """Coordinate daily-history sources without owning provider wire protocols."""

    def __init__(
        self,
        cache: DailyHistoryCache,
        eastmoney_daily: Callable[[str, str, str], pd.DataFrame],
        sina_daily: Callable[[str], pd.DataFrame],
        index_daily: Callable[[], pd.DataFrame],
        eastmoney_stock_daily: Callable[[str], pd.DataFrame],
        sina_stock_daily: Callable[[str], pd.DataFrame],
        tencent_stock_daily: Callable[[str], pd.DataFrame],
        retry_call: Callable[..., Any],
        normalizer: Callable[[pd.DataFrame, str], pd.DataFrame],
        eastmoney_source: str,
        sina_source: str,
        logger: logging.Logger | None = None,
    ):
        self.cache = cache
        self.eastmoney_daily = eastmoney_daily
        self.sina_daily = sina_daily
        self.index_daily = index_daily
        self.eastmoney_stock_daily = eastmoney_stock_daily
        self.sina_stock_daily = sina_stock_daily
        self.tencent_stock_daily = tencent_stock_daily
        self.retry_call = retry_call
        self.normalizer = normalizer
        self.eastmoney_source = eastmoney_source
        self.sina_source = sina_source
        self.logger = logger or logging.getLogger(__name__)

    def fetch_daily(self, symbol: str, start: str, end: str,
                    use_cache: bool = True) -> pd.DataFrame:
        if use_cache:
            cached = self.cache.load("daily", symbol, start, end)
            if cached is not None:
                return cached
        try:
            raw = self.retry_call(
                lambda: self.eastmoney_daily(symbol, start, end),
                source=self.eastmoney_source,
            )
        except Exception:
            raw = self.retry_call(lambda: self.sina_daily(symbol))
            raw = raw[
                (pd.to_datetime(raw["date"]) >= pd.Timestamp(start))
                & (pd.to_datetime(raw["date"]) <= pd.Timestamp(end))
            ]
        frame = self.normalizer(raw, "date")
        self.cache.save("daily", frame, symbol, start, end)
        return frame

    def stock_daily_sina(self, symbol: str) -> pd.DataFrame:
        raw = self.retry_call(
            lambda: self.sina_stock_daily(symbol), source=self.sina_source
        )
        frame = self.normalizer(raw, "date")
        frame["volume"] = frame["volume"] / 100.0
        return frame

    def stock_daily(self, symbol: str) -> pd.DataFrame:
        try:
            return self.eastmoney_stock_daily(symbol)
        except Exception as eastmoney_error:
            self.logger.info(
                "stock %s 日线 东财不可用，改用新浪：%s", symbol, eastmoney_error
            )
            try:
                return self.stock_daily_sina(symbol)
            except Exception as sina_error:
                self.logger.info(
                    "stock %s 日线 新浪失败（%s），改用腾讯",
                    symbol, sina_error,
                )
                return self.tencent_stock_daily(symbol)

    def fetch_index_daily(self, start: str, end: str,
                          use_cache: bool = True) -> pd.DataFrame:
        if use_cache:
            cached = self.cache.load("index_sh000001", start, end)
            if cached is not None:
                return cached
        raw = self.retry_call(self.index_daily)
        frame = self.normalizer(raw, "date")
        frame = frame[
            (frame["date"] >= pd.to_datetime(start))
            & (frame["date"] <= pd.to_datetime(end))
        ].reset_index(drop=True)
        self.cache.save("index_sh000001", frame, start, end)
        return frame


__all__ = ["DailyMarketDataService"]
