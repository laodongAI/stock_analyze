"""Application service registry for the market-data use cases.

The registry owns process-scoped service instances. Concrete adapters and
provider clients are assembled by app.dependencies, never by compatibility
modules such as stock_analysis.data.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(slots=True)
class MarketDataServiceRegistry:
    """Process-scoped market-data application services."""

    market_sync: Any
    daily: Any
    stock_minute: Any
    stock_kline_history: Any
    stock_daily_sync: Any
    akshare_daily_provider: Any
    retry_executor: Any

    def clear_gap_cooldown(self) -> None:
        self.market_sync.clear_gap_cooldown()


__all__ = ["MarketDataServiceRegistry"]
