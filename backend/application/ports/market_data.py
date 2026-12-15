"""Provider contract shared by market-data application workflows."""
from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class MarketDataProvider(Protocol):
    """Common application interface for external market-data providers.

    Provider-specific wire formats, symbol conventions and volume conversions
    remain inside each adapter. The persistence-safe canonical bar methods are
    minute_window() and daily(): both return OHLCV with volume normalized to
    the application's "手" unit. kline() is retained as a low-level provider
    query for compatibility; its volume may remain in provider-native units
    (notably Sina) and must not be persisted or compared across providers
    without applying the asset-specific normalization contract.
    """

    PROVIDER_NAME: str
    MAX_BARS: int

    def stock_symbol(self, code: str) -> str: ...

    def bond_symbol(self, code: str) -> str: ...

    def kline(
        self,
        symbol: str,
        scale: int = 5,
        count: int = 800,
        priority: str = "normal",
    ) -> Any: ...

    def minute_window(
        self,
        asset: str,
        symbol: str,
        period_min: int,
        beg: str,
        end: str = "20500000",
        priority: str = "normal",
    ) -> Any: ...

    def daily(
        self,
        symbol: str,
        asset: str = "stock",
        bars: int = 800,
        priority: str = "normal",
    ) -> Any: ...

    def quotes(self, symbols: Any, priority: str = "normal") -> dict: ...

    def stock_quotes(self, codes: Any, priority: str = "normal") -> dict: ...

    def bond_quotes(self, codes: Any, priority: str = "normal") -> Any: ...

    def index_quotes(self, symbols: Any, priority: str = "normal") -> dict: ...


__all__ = ["MarketDataProvider"]
