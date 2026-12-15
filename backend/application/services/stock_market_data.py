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

        def fetch_from(provider_name: str, provider: MarketDataProvider,
                       provider_symbol: str, beg: str, end: str) -> pd.DataFrame:
            frame = provider.minute_window(
                "stock", provider_symbol, int(period), beg, end
            ).copy()
            # All three stock minute adapters normalize volume to lots (手).
            # Persist the actual fallback source with the fetched bars.
            frame.attrs["volume_metadata"] = {
                "source": {
                    "eastmoney": "eastmoney_push2his",
                    "sina": "sina_kline",
                    "tencent": "tencent_kline",
                }[provider_name],
                "unit": "手",
                "mode": "per_bar",
                "period": str(period),
            }
            return frame

        def fetch_window(beg: str, end: str) -> pd.DataFrame:
            try:
                return fetch_from("eastmoney", eastmoney, eastmoney_symbol, beg, end)
            except Exception as eastmoney_error:
                self.logger.info("stock %s %s分钟 东财不可用，改用新浪：%s",
                                 symbol, period, eastmoney_error)
                try:
                    return fetch_from(
                        "sina", sina, sina.stock_symbol(symbol), beg, end
                    )
                except Exception as sina_error:
                    self.logger.info("stock %s %s分钟 新浪失败（%s），改用腾讯",
                                     symbol, period, sina_error)
                    return fetch_from(
                        "tencent", tencent, tencent.stock_symbol(symbol), beg, end
                    )

        return self.accumulate_minute("stock", symbol, period, fetch_window,
                                      page_limit=page_limit)


__all__ = ["StockMarketDataService"]
