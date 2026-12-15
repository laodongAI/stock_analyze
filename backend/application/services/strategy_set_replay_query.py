"""Application query service for strategy-set replay market data."""
from __future__ import annotations

from typing import Any, Callable, Protocol

import pandas as pd


class StrategySetReplayMarketBars(Protocol):
    def load_minute(self, asset: str, code: str, period: str) -> pd.DataFrame: ...


class StrategySetReplayQueryService:
    def __init__(
        self, market_bars: StrategySetReplayMarketBars,
        list_run_fills: Callable[..., list[dict[str, Any]]],
    ) -> None:
        self._market_bars = market_bars
        self._list_run_fills = list_run_fills

    def bond_five_minute_bars(self, code: str) -> pd.DataFrame:
        """Preserve the historical 5/5m fallback while reading via the V1 port."""
        for period in ("5", "5m"):
            frame = self._market_bars.load_minute("bond", code, period)
            if frame is not None and not frame.empty:
                return frame
        return pd.DataFrame()

    def run_fills(self, run_id: str, *, limit: int = 2000) -> list[dict[str, Any]]:
        return self._list_run_fills(run_id, limit=limit)


__all__ = ["StrategySetReplayQueryService"]
