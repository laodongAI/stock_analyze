"""Infrastructure adapter for the historical V1 live-market data provider."""
from __future__ import annotations

from typing import Any


class LegacyStrategySetLiveMarket:
    def __init__(self, provider: Any = None) -> None:
        if provider is None:
            from stock_analysis.strategy_set_data import LiveMarket
            provider = LiveMarket()
        self._provider = provider

    def profile(self, code: str):
        return self._provider.profile(code)

    def bond_5m(self, code: str):
        return self._provider.bond_5m(code)

    def stock_5m(self, code: str):
        return self._provider.stock_5m(code)

    def bond_1m(self, code: str):
        return self._provider.bond_1m(code)

    def index_5m(self):
        return self._provider.index_5m()

    def candidates(self, limit: int = 40):
        return self._provider.candidates(limit=limit)


__all__ = ["LegacyStrategySetLiveMarket"]
