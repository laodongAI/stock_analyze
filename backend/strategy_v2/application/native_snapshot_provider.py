"""Build and assemble multi-asset V2 feature snapshots from point-in-time bars."""
from __future__ import annotations

from datetime import datetime
from typing import Mapping, Sequence, Any

from backend.strategy_v2.indicators import Bar
from .multi_timeframe_features import (
    AssemblyPolicy, FeatureAlias, FeatureAssemblyError, FeatureSnapshot,
    assemble_multi_timeframe_features,
)
from .native_price_features import derive_price_structure_features_from_5m
from .native_context_features import derive_stock_context_features, derive_index_context_features
from .native_30m_macd import derive_30m_macd_exit_features
from .native_session_features import derive_session_features
from .native_forming_kdj import derive_v1_forming_15m_kdj
from .native_selection_features import derive_v1_selection_features


def _feature_snapshots(
    result: Mapping[str, Any], *, symbol: str, as_of: datetime,
) -> list[FeatureSnapshot]:
    meta = result.get("__meta__")
    if not isinstance(meta, Mapping):
        raise FeatureAssemblyError("native_builder_metadata_missing")
    provenance = meta.get("feature_provenance")
    if not isinstance(provenance, Mapping):
        raise FeatureAssemblyError("native_builder_feature_provenance_missing")
    groups: dict[tuple[str, str, str, str, str, str], dict[str, Any]] = {}
    for key, value in result.items():
        if key == "__meta__":
            continue
        p = provenance.get(key)
        if not isinstance(p, Mapping):
            raise FeatureAssemblyError(f"feature_provenance_missing:{key}")
        asset_type = str(p.get("asset_type") or meta.get("asset_type") or "")
        timeframe = str(p.get("timeframe") or meta.get("timeframe") or "")
        stamp = str(p.get("bar_timestamp") or meta.get("bar_timestamp") or "")
        source = str(p.get("source") or meta.get("source") or "")
        revision = str(p.get("source_revision") or meta.get("source_revision") or "")
        basis = str(p.get("price_basis") or meta.get("price_basis") or "")
        identity = (asset_type, symbol, timeframe, stamp, source, revision + "|" + basis)
        group = groups.setdefault(identity, {"values": {}, "valid": {}, "fresh": {}, "warm": {}})
        if key in group["values"]:
            raise FeatureAssemblyError(f"duplicate_native_feature:{key}")
        group["values"][key] = value
        group["valid"][key] = meta.get("feature_validity", {}).get(key) is True
        group["fresh"][key] = meta.get("feature_fresh", {}).get(key) is True
        group["warm"][key] = meta.get("feature_warmup_complete", {}).get(key) is True

    snapshots = []
    for identity, group in groups.items():
        asset_type, sym, timeframe, stamp, source, revision_basis = identity
        revision, basis = revision_basis.split("|", 1)
        from datetime import datetime as dt
        bar_stamp = dt.fromisoformat(stamp.replace("Z", "+00:00"))
        snapshots.append(FeatureSnapshot(
            asset_type=asset_type, symbol=sym, timeframe=timeframe,
            as_of=as_of, bar_timestamp=bar_stamp, source=source,
            source_revision=revision, price_basis=basis, closed_bar=meta.get("closed_bar") is True,
            values=group["values"], feature_validity=group["valid"],
            feature_fresh=group["fresh"], feature_warmup_complete=group["warm"],
            feature_provenance={key: dict(provenance[key]) for key in group["values"]},
        ))
    return snapshots


def build_native_multi_asset_decision_snapshot(
    *,
    bond_symbol: str, stock_symbol: str, index_symbol: str,
    bond_5m_bars: Sequence[Bar], bond_previous_5m_bars: Sequence[Bar],
    stock_5m_bars: Sequence[Bar], stock_previous_5m_bars: Sequence[Bar],
    index_5m_bars: Sequence[Bar], index_previous_5m_bars: Sequence[Bar],
    daily_snapshots: Sequence[FeatureSnapshot],
    source_info: Mapping[str, Mapping[str, str]],
    volume_trusted: Mapping[str, bool],
    aliases: Sequence[FeatureAlias],
    as_of: datetime,
    policy: AssemblyPolicy | None = None,
) -> dict[str, Any]:
    """Compute bond/stock/index 5m/15m/30m/session features, add daily snapshots,
    then assemble all aliases at exactly one decision as_of.

    Daily bars remain supplied by the authoritative market-data provider. This
    function does not fabricate daily data or infer volume trust.
    """
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise FeatureAssemblyError("decision_as_of_timezone_missing")
    for asset in ("bond", "stock", "index"):
        info = source_info.get(asset)
        if not isinstance(info, Mapping) or not all(
            isinstance(info.get(k), str) and info.get(k).strip()
            for k in ("source", "source_revision", "price_basis")
        ):
            raise FeatureAssemblyError(f"source_info_missing:{asset}")
        if not isinstance(volume_trusted.get(asset), bool):
            raise FeatureAssemblyError(f"volume_trust_missing:{asset}")

    bond_info, stock_info, index_info = source_info["bond"], source_info["stock"], source_info["index"]
    bond_price = derive_price_structure_features_from_5m(
        bond_5m_bars=bond_5m_bars, as_of=as_of,
        source=bond_info["source"], source_revision=bond_info["source_revision"],
        price_basis=bond_info["price_basis"], volume_trusted=volume_trusted["bond"],
    )
    stock_context = derive_stock_context_features(
        stock_5m_bars=stock_5m_bars, as_of=as_of,
        source=stock_info["source"], source_revision=stock_info["source_revision"],
        price_basis=stock_info["price_basis"],
    )
    index_context = derive_index_context_features(
        index_5m_bars=index_5m_bars, as_of=as_of,
        source=index_info["source"], source_revision=index_info["source_revision"],
        price_basis=index_info["price_basis"], volume_trusted=volume_trusted["index"],
    )
    trend30 = derive_30m_macd_exit_features(
        bond_5m_bars=bond_5m_bars, as_of=as_of,
        source=bond_info["source"], source_revision=bond_info["source_revision"],
        price_basis=bond_info["price_basis"],
    )
    selection_features = derive_v1_selection_features(
        bond_5m_bars=bond_5m_bars, as_of=as_of, source=bond_info["source"],
        source_revision=bond_info["source_revision"], price_basis=bond_info["price_basis"],
    )
    forming_kdj = derive_v1_forming_15m_kdj(
        bond_5m_bars=bond_5m_bars, as_of=as_of, source=bond_info["source"],
        source_revision=bond_info["source_revision"], price_basis=bond_info["price_basis"],
    )
    session = derive_session_features(
        bond_current_5m=bond_5m_bars, bond_previous_5m=bond_previous_5m_bars,
        stock_current_5m=stock_5m_bars, stock_previous_5m=stock_previous_5m_bars,
        index_current_5m=index_5m_bars, index_previous_5m=index_previous_5m_bars,
        as_of=as_of, source=bond_info["source"],
        source_revision=bond_info["source_revision"], price_basis=bond_info["price_basis"],
        stock_source_info=stock_info, index_source_info=index_info,
    )

    collected: list[FeatureSnapshot] = []
    for result, symbol in (
        (bond_price, bond_symbol), (stock_context, stock_symbol),
        (index_context, index_symbol), (trend30, bond_symbol), (session, bond_symbol),
        (forming_kdj, bond_symbol), (selection_features, bond_symbol),
    ):
        collected.extend(_feature_snapshots(result, symbol=symbol, as_of=as_of))
    merged: dict[tuple[str, str, str], FeatureSnapshot] = {}
    for item in collected:
        key = (item.asset_type, item.symbol, item.timeframe)
        existing = merged.get(key)
        if existing is None:
            merged[key] = item
            continue
        if (existing.as_of != item.as_of or existing.source != item.source
                or existing.source_revision != item.source_revision or existing.price_basis != item.price_basis):
            raise FeatureAssemblyError(f"native_snapshot_provenance_conflict:{key}")
        overlap = set(existing.values) & set(item.values)
        if overlap:
            raise FeatureAssemblyError(f"native_snapshot_feature_collision:{key}:{sorted(overlap)}")
        merged[key] = FeatureSnapshot(
            asset_type=item.asset_type, symbol=item.symbol, timeframe=item.timeframe,
            as_of=item.as_of, bar_timestamp=item.bar_timestamp, source=item.source,
            source_revision=item.source_revision, price_basis=item.price_basis,
            closed_bar=existing.closed_bar and item.closed_bar,
            values={**existing.values, **item.values},
            feature_validity={**existing.feature_validity, **item.feature_validity},
            feature_fresh={**existing.feature_fresh, **item.feature_fresh},
            feature_warmup_complete={**existing.feature_warmup_complete, **item.feature_warmup_complete},
            feature_provenance={**existing.feature_provenance, **item.feature_provenance},
        )
    snapshots = list(merged.values())
    snapshots.extend(daily_snapshots)
    if any(item.as_of != as_of for item in daily_snapshots):
        raise FeatureAssemblyError("daily_snapshot_as_of_mismatch")
    return assemble_multi_timeframe_features(
        snapshots, aliases, as_of=as_of, policy=policy,
        primary_timeframe="5m",
        primary_asset_type="bond", primary_symbol=bond_symbol,
    )
