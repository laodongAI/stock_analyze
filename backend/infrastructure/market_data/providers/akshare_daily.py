"""AkShare adapter for A-share and index daily-history endpoints."""
from __future__ import annotations

from typing import Any, Callable

import pandas as pd


class AkShareDailyProvider:
    def __init__(self, client: Any):
        self.client = client

    def fetch_daily(self, symbol: str, start: str, end: str) -> pd.DataFrame:
        function = (
            getattr(self.client, "stock_zh_a_hist_em", None)
            or getattr(self.client, "stock_zh_a_hist")
        )
        return function(
            symbol=symbol, period="daily", start_date=start,
            end_date=end, adjust="qfq",
        )

    def fetch_sina_daily(self, symbol: str) -> pd.DataFrame:
        function = (
            getattr(self.client, "stock_zh_a_hist_sina", None)
            or getattr(self.client, "stock_zh_a_daily")
        )
        prefix = (
            "sh" if symbol.startswith(("6", "9", "5"))
            else "bj" if symbol.startswith(("4", "8"))
            else "sz"
        )
        return function(symbol=f"{prefix}{symbol}", adjust="qfq")

    def fetch_sina_stock_daily(
        self, symbol: str, stock_symbol: Callable[[str], str],
    ) -> pd.DataFrame:
        function = (
            getattr(self.client, "stock_zh_a_hist_sina", None)
            or getattr(self.client, "stock_zh_a_daily")
        )
        return function(symbol=stock_symbol(symbol), adjust="qfq")

    def fetch_index_daily(self) -> pd.DataFrame:
        return self.client.stock_zh_index_daily(symbol="sh000001")


__all__ = ["AkShareDailyProvider"]
