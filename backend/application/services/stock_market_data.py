"""Application orchestration for stock minute data provider fallback."""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping

import pandas as pd

from application.ports.market_data import MarketDataProvider


class StockMarketDataService:
    """Apply the established EastMoney -> Sina -> Tencent stock-bar fallback chain."""

    def __init__(self, providers: Mapping[str, MarketDataProvider],
                 accumulate_minute: Callable[..., pd.DataFrame],
                 logger: logging.Logger | None = None):
        self.providers = providers
        self.accumulate_minute = accumulate_minute
        self.logger = logger or logging.getLogger(__name__)

    def fetch_minute(self, symbol: str, period: str = "15",
                     page_limit: int | None = None) -> pd.DataFrame:
        eastmoney = self.providers["eastmoney"]
        sina = self.providers["sina"]
        tencent = self.providers["tencent"]
        eastmoney_symbol = eastmoney.stock_symbol(symbol)

        def fetch_window(beg: str, end: str) -> pd.DataFrame:
            try:
                return eastmoney.minute_window("stock", eastmoney_symbol,
                                               int(period), beg, end)
            except Exception as eastmoney_error:
                self.logger.info("stock %s %s分钟 东财不可用，改用新浪：%s",
                                 symbol, period, eastmoney_error)
                try:
                    return sina.minute_window("stock", sina.stock_symbol(symbol),
                                              int(period), beg, end)
                except Exception as sina_error:
                    self.logger.info("stock %s %s分钟 新浪失败（%s），改用腾讯",
                                     symbol, period, sina_error)
                    return tencent.minute_window("stock", tencent.stock_symbol(symbol),
                                                 int(period), beg, end)

        return self.accumulate_minute("stock", symbol, period, fetch_window,
                                      page_limit=page_limit)


__all__ = ["StockMarketDataService"]
