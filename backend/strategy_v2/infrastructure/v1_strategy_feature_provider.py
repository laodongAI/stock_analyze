"""Composable point-in-time features for bond, stock, index and sector assets."""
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

    def _merge_asset_snapshot(self, features: dict[str, Any], *, asset: str,
                              code: str, timeframe: str, as_of: datetime,
                              history_limit: int) -> str:
        request = self.market.indicator_request(
            asset=asset, code=code, timeframe=timeframe, as_of=as_of, limit=history_limit,
        )
        snapshot = self.indicators.calculate(request)
        interval = self._bar_interval(timeframe)
        age = None if snapshot.bar_timestamp is None else (as_of - snapshot.bar_timestamp).total_seconds()
        fresh = age is not None and 0 <= age <= interval.total_seconds() * self.max_bar_age_multiplier
        prefix = {"stock": "stock", "index": "index", "sector": "sector"}[asset]
        metadata = features["__meta__"]
        namespaced_values = {f"{prefix}_{key}": item for key, item in snapshot.values.items()}
        for key, series in snapshot.history.items():
            if len(series) >= 2:
                namespaced_values[f"prev_{prefix}_{key}"] = series[-2]
        for feature_key, item in namespaced_values.items():
            features[feature_key] = item.value
            metadata.setdefault("feature_units", {})[feature_key] = item.unit
            metadata.setdefault("feature_validity", {})[feature_key] = bool(item.valid)
            metadata.setdefault("feature_fresh", {})[feature_key] = bool(fresh)
            metadata.setdefault("feature_warmup_complete", {})[feature_key] = bool(snapshot.warmup_complete)
        metadata = features["__meta__"]
        metadata[f"{prefix}_bar_timestamp"] = (
            snapshot.bar_timestamp.isoformat() if snapshot.bar_timestamp else None
        )
        metadata[f"{prefix}_fresh"] = bool(fresh)
        metadata[f"{prefix}_warmup_complete"] = bool(snapshot.warmup_complete)
        features[f"{prefix}_bar_timestamp"] = (
            snapshot.bar_timestamp.isoformat() if snapshot.bar_timestamp else None
        )
        features[f"{prefix}_timeframe"] = timeframe
        return request.source_revision

    def build(self, *, bond_code: str, stock_code: str | None, timeframe: str,
              as_of: datetime, history_limit: int = 5000,
              index_code: str | None = None,
              sector_code: str | None = None) -> dict[str, Any]:
        bond_request = self.market.indicator_request(
            asset="bond", code=bond_code, timeframe=timeframe, as_of=as_of, limit=history_limit,
        )
        stock_bars = None
        stock_revision = None
        if stock_code:
            stock_request = self.market.indicator_request(
                asset="stock", code=stock_code, timeframe=timeframe, as_of=as_of, limit=history_limit,
            )
            stock_bars = stock_request.bars
            stock_revision = stock_request.source_revision
        snapshot = self.indicators.calculate(bond_request, stock_bars=stock_bars)
        interval = self._bar_interval(timeframe)
        bar_age = None if snapshot.bar_timestamp is None else (as_of - snapshot.bar_timestamp).total_seconds()
        max_age = interval.total_seconds() * self.max_bar_age_multiplier
        fresh = bar_age is not None and 0 <= bar_age <= max_age
        features = snapshot.as_features(fresh=fresh)
        metadata = features["__meta__"]

        # Add separate, explicitly namespaced technical features. Each asset keeps
        # its own as-of timestamp, freshness, validity, warmup and source revision.
        auxiliary_revisions: dict[str, str] = {"bond": bond_request.source_revision}
        if stock_code:
            auxiliary_revisions["stock"] = self._merge_asset_snapshot(
                features, asset="stock", code=stock_code, timeframe=timeframe,
                as_of=as_of, history_limit=history_limit,
            )
        if index_code:
            auxiliary_revisions["index"] = self._merge_asset_snapshot(
                features, asset="index", code=index_code, timeframe=timeframe,
                as_of=as_of, history_limit=history_limit,
            )
        if sector_code:
            auxiliary_revisions["sector"] = self._merge_asset_snapshot(
                features, asset="sector", code=sector_code, timeframe=timeframe,
                as_of=as_of, history_limit=history_limit,
            )

        metadata["asset_source_revisions"] = dict(auxiliary_revisions)
        metadata["asset_codes"] = {
            "bond": str(bond_code),
            **({"stock": str(stock_code)} if stock_code else {}),
            **({"index": str(index_code)} if index_code else {}),
            **({"sector": str(sector_code)} if sector_code else {}),
        }

        # Preserve the exact completed source Bar separately from derived indicators.
        source_bar = next(
            (item for item in bond_request.bars if item.timestamp == snapshot.bar_timestamp),
            None,
        )
        if source_bar is None or source_bar.is_closed is not True:
            raise ValueError("indicator snapshot has no matching completed source OHLCV Bar")
        features["__market_bar__"] = {
            "schema_version": 1,
            "timestamp": source_bar.timestamp.isoformat(),
            "open": float(source_bar.open),
            "high": float(source_bar.high),
            "low": float(source_bar.low),
            "close": float(source_bar.close),
            "volume": float(source_bar.volume),
            "volume_unit": bond_request.volume_metadata.get("unit", "unknown"),
            "volume_source": bond_request.volume_metadata.get("source"),
            "volume_mode": bond_request.volume_metadata.get("mode"),
            "volume_period": bond_request.volume_metadata.get("period"),
            "volume_trusted": bool(bond_request.volume_metadata),
            "is_closed": True,
            "source": bond_request.source,
            "source_revision": bond_request.source_revision,
            "price_basis": bond_request.price_basis,
            "timeframe": timeframe,
            "as_of": as_of.isoformat(),
            "indicator_implementation": snapshot.implementation_version,
        }
        metadata["source_revision"] = sha256(json.dumps({
            "bond": metadata.get("source_revision"),
            "stock": stock_revision,
            "auxiliary": auxiliary_revisions,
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
