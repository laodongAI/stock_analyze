"""Composable point-in-time V1 feature pipeline for a single completed Bar."""
from __future__ import annotations

from datetime import datetime, timedelta
from hashlib import sha256
import json
from typing import Any

from backend.strategy_v2.indicators import IndicatorService
from backend.strategy_v2.infrastructure.v1_market_data_adapter import V1SQLiteMarketDataAdapter
from backend.strategy_v2.infrastructure.v1_bond_feature_provider import V1BondFeatureProvider


class V1StrategyFeatureProvider:
    def __init__(self, database_path: str = "data_cache/store.db",
                 indicator_service: IndicatorService | None = None,
                 *, max_bar_age_multiplier: float = 2.0) -> None:
        self.market = V1SQLiteMarketDataAdapter(database_path)
        self.bond = V1BondFeatureProvider(database_path)
        self.indicators = indicator_service or IndicatorService()
        self.max_bar_age_multiplier = max_bar_age_multiplier

    @staticmethod
    def _bar_interval(timeframe: str) -> timedelta:
        if timeframe.endswith("m"):
            return timedelta(minutes=int(timeframe[:-1]))
        if timeframe in {"1d", "daily"}:
            return timedelta(days=1)
        raise ValueError(f"unsupported strategy timeframe: {timeframe}")

    def build(self, *, bond_code: str, stock_code: str | None, timeframe: str,
              as_of: datetime, history_limit: int = 5000) -> dict[str, Any]:
        bond_request = self.market.indicator_request(
            asset="bond", code=bond_code, timeframe=timeframe, as_of=as_of, limit=history_limit,
        )
        stock_bars = None
        stock_revision = None
        if stock_code:
            stock_loaded = self.market.load(
                asset="stock", code=stock_code, timeframe=timeframe,
                as_of=as_of, limit=history_limit,
            )
            stock_bars = stock_loaded.bars
            stock_revision = stock_loaded.source_revision
        snapshot = self.indicators.calculate(bond_request, stock_bars=stock_bars)
        interval = self._bar_interval(timeframe)
        bar_age = None if snapshot.bar_timestamp is None else (as_of - snapshot.bar_timestamp).total_seconds()
        max_age = interval.total_seconds() * self.max_bar_age_multiplier
        fresh = bar_age is not None and 0 <= bar_age <= max_age
        features = snapshot.as_features(fresh=fresh)
        metadata = features["__meta__"]
        metadata["source_revision"] = sha256(json.dumps({
            "bond": metadata.get("source_revision"), "stock": stock_revision,
        }, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        result = self.bond.build(
            code=bond_code, as_of=as_of, bar_timestamp=snapshot.bar_timestamp or as_of,
            timeframe=timeframe, indicator_features=features, indicator_metadata=metadata,
        )
        result["__meta__"]["bar_age_seconds"] = bar_age
        result["__meta__"]["fresh"] = bool(result["__meta__"]["fresh"] and fresh)
        result["__meta__"]["warmup_complete"] = snapshot.warmup_complete
        result["__meta__"]["validity"] = (
            "valid" if result["__meta__"]["validity"] == "valid" and fresh else "degraded"
        )
        return result
