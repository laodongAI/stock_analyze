"""Read-only probe for legacy V1 5m bars; never upgrades bar time to exchange time."""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
from typing import Any

from backend.strategy_v2.infrastructure.v1_market_data_adapter import V1SQLiteMarketDataAdapter


class CB5MShadowMarketDataProbe:
    """Inspect V1 coverage and provenance without producing trigger-eligible bars."""

    def __init__(self, adapter: V1SQLiteMarketDataAdapter) -> None:
        self._adapter = adapter

    def inspect_bond(self, *, code: str, as_of: datetime, limit: int = 24) -> dict[str, Any]:
        loaded = self._adapter.load(
            asset="bond", code=code, timeframe="5m",
            as_of=as_of, limit=limit,
        )
        stamps = [bar.timestamp.isoformat() for bar in loaded.bars]
        return {
            "asset": loaded.asset,
            "code": loaded.code,
            "timeframe": loaded.timeframe,
            "bar_count": len(loaded.bars),
            "first_bar_time": stamps[0] if stamps else None,
            "last_bar_time": stamps[-1] if stamps else None,
            "source_revision": loaded.source_revision,
            "volume_metadata": dict(loaded.volume_metadata),
            "source": loaded.source,
            "time_semantics": "LEGACY_BAR_TIME_ONLY",
            "exchange_ts_available": False,
            "ingested_ts_available": False,
            "source_batch_id_available": False,
            "live_signal_eligible": False,
        }


__all__ = ["CB5MShadowMarketDataProbe"]
