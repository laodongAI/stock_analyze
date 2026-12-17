"""AKShare convertible-bond and stock quote adapter.

This adapter owns AKShare's renamed public API compatibility. Application and
legacy facade code should depend on these stable methods rather than probing
the third-party module directly.
"""
from __future__ import annotations

from typing import Any


class AkShareBondProvider:
    """Normalize the supported AKShare bond/stock API entry points."""

    def __init__(self, client: Any) -> None:
        self.client = client

    def resolve(self, *names: str):
        for name in names:
            function = getattr(self.client, name, None)
            if callable(function):
                return function
        raise AttributeError("AKShare缺少可转债接口：" + "/".join(names))

    def realtime_spot(self):
        return self.resolve("bond_cb_realtime_sina", "bond_zh_hs_cov_spot")()

    def minute_history(self, *, symbol: str, period: str, **kwargs: Any):
        return self.resolve("bond_cb_hist_min_em", "bond_zh_hs_cov_min")(
            symbol=symbol, period=period, **kwargs,
        )

    def daily_history(self, *, symbol: str):
        return self.resolve("bond_cb_daily_sina", "bond_zh_hs_cov_daily")(
            symbol=symbol,
        )

    def index_daily(self, *, symbol: str):
        """Fetch index daily bars across AKShare's renamed Sina endpoint."""
        return self.resolve("index_zh_daily_sina", "stock_zh_index_daily")(
            symbol=symbol,
        )

    def stock_bid_ask(self, *, symbol: str):
        return self.client.stock_bid_ask_em(symbol=symbol)


__all__ = ["AkShareBondProvider"]
