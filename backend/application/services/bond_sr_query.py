"""Application query for lightweight bond support/resistance OHLC payloads."""
from __future__ import annotations

from typing import Any


class BondSupportResistanceQueryService:
    def __init__(self, *, fetch_bond_tail: Any, quote_cache: Any,
                 supported_periods: tuple[str, ...]) -> None:
        self._fetch = fetch_bond_tail
        self._cache = quote_cache
        self._periods = frozenset(supported_periods)

    def query(self, code: str, period: str) -> dict[str, Any]:
        if period not in self._periods:
            raise ValueError(f"不支持的周期 {period}")

        def load():
            frame = self._fetch(code, period)
            if frame is None or frame.empty:
                return {"code": code, "period": period, "ohlc": []}
            return {
                "code": code, "period": period,
                "ohlc": frame[["open", "close", "low", "high"]].values.tolist(),
            }

        ttl_seconds = 10 if self._cache.is_trading_time() else 600
        return self._cache.get_or_build(
            f"bond_sr_ohlc_{code}_{period}", ttl_seconds, load,
        )


__all__ = ["BondSupportResistanceQueryService"]
