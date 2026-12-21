"""Strict cross-asset timestamp alignment for point-in-time strategy features.

This layer validates source-backed snapshots. It never forward-fills, interpolates,
or substitutes a neighbouring asset's bar when a required observation is absent.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from types import MappingProxyType
from typing import Mapping
from zoneinfo import ZoneInfo

from backend.strategy_v2.application.multi_timeframe_features import (
    FeatureAssemblyError,
    FeatureSnapshot,
    SUPPORTED_TIMEFRAMES,
    elapsed_market_age,
)


ASSETS = frozenset({"bond", "stock", "index", "sector"})


@dataclass(frozen=True, slots=True)
class CrossAssetAlignmentPolicy:
    timeframe: str
    max_age: timedelta
    max_timestamp_skew: timedelta = timedelta(0)
    require_exact_timestamp: bool = True
    require_same_as_of: bool = True
    require_closed_bars: bool = True
    require_same_price_basis: bool = True
    require_same_session_date: bool = True
    session_timezone: str = "Asia/Shanghai"

    def __post_init__(self) -> None:
        if self.timeframe not in SUPPORTED_TIMEFRAMES:
            raise FeatureAssemblyError("cross_asset_timeframe_unsupported")
        if not isinstance(self.max_age, timedelta) or self.max_age.total_seconds() < 0:
            raise FeatureAssemblyError("cross_asset_max_age_invalid")
        if (not isinstance(self.max_timestamp_skew, timedelta)
                or self.max_timestamp_skew.total_seconds() < 0):
            raise FeatureAssemblyError("cross_asset_timestamp_skew_invalid")
        for name in ("require_exact_timestamp", "require_same_as_of",
                     "require_closed_bars", "require_same_price_basis",
                     "require_same_session_date"):
            if not isinstance(getattr(self, name), bool):
                raise FeatureAssemblyError(f"cross_asset_policy_flag_invalid:{name}")
        try:
            ZoneInfo(self.session_timezone)
        except Exception as exc:
            raise FeatureAssemblyError("cross_asset_session_timezone_invalid") from exc
        if self.require_exact_timestamp and self.max_timestamp_skew.total_seconds() != 0:
            raise FeatureAssemblyError("exact_timestamp_requires_zero_skew")


@dataclass(frozen=True, slots=True)
class AlignedAssetSet:
    as_of: datetime
    timeframe: str
    anchor_asset: str
    anchor_symbol: str
    members: Mapping[str, FeatureSnapshot]
    bar_timestamps: Mapping[str, datetime]
    timestamp_skew: timedelta
    alignment_status: str
    alignment_id: str

    def __post_init__(self) -> None:
        if self.as_of.tzinfo is None or self.as_of.utcoffset() is None:
            raise FeatureAssemblyError("aligned_set_as_of_timezone_missing")
        if self.alignment_status not in {"exact", "within_tolerance"}:
            raise FeatureAssemblyError("aligned_set_status_invalid")
        object.__setattr__(self, "members", MappingProxyType(dict(self.members)))
        object.__setattr__(self, "bar_timestamps", MappingProxyType(dict(self.bar_timestamps)))


def align_cross_asset_snapshots(
    snapshots: tuple[FeatureSnapshot, ...] | list[FeatureSnapshot],
    *,
    required_assets: Mapping[str, str],
    as_of: datetime,
    policy: CrossAssetAlignmentPolicy,
    anchor_asset: str = "bond",
) -> AlignedAssetSet:
    """Validate one timeframe's bond/stock/index/sector snapshots at a decision time."""
    if not isinstance(as_of, datetime) or as_of.tzinfo is None or as_of.utcoffset() is None:
        raise FeatureAssemblyError("cross_asset_as_of_timezone_missing")
    if not isinstance(required_assets, Mapping) or len(required_assets) < 2:
        raise FeatureAssemblyError("cross_asset_requires_two_or_more_assets")
    if anchor_asset not in required_assets:
        raise FeatureAssemblyError("cross_asset_anchor_missing")
    if any(asset not in ASSETS or not isinstance(symbol, str) or not symbol.strip()
           for asset, symbol in required_assets.items()):
        raise FeatureAssemblyError("cross_asset_required_identity_invalid")
    lookup: dict[tuple[str, str, str], FeatureSnapshot] = {}
    for snapshot in snapshots:
        if not isinstance(snapshot, FeatureSnapshot):
            raise FeatureAssemblyError("cross_asset_snapshot_type_invalid")
        key = (snapshot.asset_type, snapshot.symbol, snapshot.timeframe)
        if key in lookup:
            raise FeatureAssemblyError(f"cross_asset_duplicate_snapshot:{key}")
        lookup[key] = snapshot

    members: dict[str, FeatureSnapshot] = {}
    timestamps: dict[str, datetime] = {}
    for asset, symbol in sorted(required_assets.items()):
        key = (asset, symbol, policy.timeframe)
        snapshot = lookup.get(key)
        if snapshot is None:
            raise FeatureAssemblyError(f"cross_asset_member_missing:{asset}:{symbol}:{policy.timeframe}")
        if policy.require_same_as_of and snapshot.as_of != as_of:
            raise FeatureAssemblyError(f"cross_asset_as_of_mismatch:{asset}:{symbol}")
        if snapshot.bar_timestamp > as_of:
            raise FeatureAssemblyError(f"cross_asset_future_bar:{asset}:{symbol}")
        age = elapsed_market_age(as_of, snapshot.bar_timestamp, snapshot.timeframe)
        if age < timedelta(0) or age > policy.max_age:
            raise FeatureAssemblyError(f"cross_asset_bar_stale:{asset}:{symbol}")
        if policy.require_closed_bars and not snapshot.closed_bar:
            raise FeatureAssemblyError(f"cross_asset_bar_not_closed:{asset}:{symbol}")
        if policy.require_same_price_basis and snapshot.price_basis != next(
            iter(members.values()), snapshot
        ).price_basis:
            raise FeatureAssemblyError("cross_asset_price_basis_mismatch")
        # Validate per-feature timestamps as well as the containing snapshot.
        for feature, provenance in snapshot.feature_provenance.items():
            raw_stamp = provenance.get("bar_timestamp")
            if raw_stamp is None:
                feature_stamp = snapshot.bar_timestamp
            elif isinstance(raw_stamp, datetime):
                feature_stamp = raw_stamp
            elif isinstance(raw_stamp, str):
                try:
                    feature_stamp = datetime.fromisoformat(raw_stamp.replace("Z", "+00:00"))
                except ValueError as exc:
                    raise FeatureAssemblyError(f"cross_asset_feature_timestamp_invalid:{asset}:{feature}") from exc
            else:
                raise FeatureAssemblyError(f"cross_asset_feature_timestamp_invalid:{asset}:{feature}")
            if feature_stamp.tzinfo is None or feature_stamp.utcoffset() is None or feature_stamp > as_of:
                raise FeatureAssemblyError(f"cross_asset_feature_timestamp_not_point_in_time:{asset}:{feature}")
            if elapsed_market_age(as_of, feature_stamp, snapshot.timeframe) > policy.max_age:
                raise FeatureAssemblyError(f"cross_asset_feature_stale:{asset}:{feature}")
        members[asset] = snapshot
        timestamps[asset] = snapshot.bar_timestamp

    ordered = list(timestamps.values())
    skew = max(ordered) - min(ordered)
    if policy.require_exact_timestamp and skew != timedelta(0):
        raise FeatureAssemblyError("cross_asset_bar_timestamp_mismatch")
    if skew > policy.max_timestamp_skew:
        raise FeatureAssemblyError("cross_asset_bar_timestamp_skew_exceeded")
    if policy.require_same_session_date:
        zone = ZoneInfo(policy.session_timezone)
        dates = {stamp.astimezone(zone).date() for stamp in ordered}
        if len(dates) != 1:
            raise FeatureAssemblyError("cross_asset_session_date_mismatch")

    anchor = members[anchor_asset]
    payload = {
        "as_of": as_of.astimezone(timezone.utc).isoformat(),
        "timeframe": policy.timeframe,
        "anchor": [anchor_asset, anchor.symbol],
        "members": [
            [asset, snap.symbol, snap.bar_timestamp.astimezone(timezone.utc).isoformat(),
             snap.source, snap.source_revision, snap.price_basis, snap.closed_bar]
            for asset, snap in sorted(members.items())
        ],
        "policy": {
            "max_age_seconds": policy.max_age.total_seconds(),
            "max_timestamp_skew_seconds": policy.max_timestamp_skew.total_seconds(),
            "require_exact_timestamp": policy.require_exact_timestamp,
            "require_same_session_date": policy.require_same_session_date,
            "session_timezone": policy.session_timezone,
        },
    }
    alignment_id = sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return AlignedAssetSet(
        as_of=as_of, timeframe=policy.timeframe,
        anchor_asset=anchor_asset, anchor_symbol=anchor.symbol,
        members=members, bar_timestamps=timestamps,
        timestamp_skew=skew,
        alignment_status="exact" if skew == timedelta(0) else "within_tolerance",
        alignment_id=alignment_id,
    )



@dataclass(frozen=True, slots=True)
class AlignedMultiTimeframeAssetSet:
    as_of: datetime
    groups: Mapping[str, AlignedAssetSet]
    alignment_id: str

    def __post_init__(self) -> None:
        if self.as_of.tzinfo is None or self.as_of.utcoffset() is None:
            raise FeatureAssemblyError("aligned_multi_timeframe_as_of_timezone_missing")
        object.__setattr__(self, "groups", MappingProxyType(dict(self.groups)))


def align_cross_asset_multi_timeframe_snapshots(
    snapshots: tuple[FeatureSnapshot, ...] | list[FeatureSnapshot],
    *,
    required_assets: Mapping[str, str],
    as_of: datetime,
    policies: Mapping[str, CrossAssetAlignmentPolicy],
    anchor_asset: str = "bond",
) -> AlignedMultiTimeframeAssetSet:
    """Align required assets independently at every required timeframe."""
    if not isinstance(policies, Mapping) or not policies:
        raise FeatureAssemblyError("cross_asset_timeframe_policies_missing")
    if any(timeframe not in SUPPORTED_TIMEFRAMES for timeframe in policies):
        raise FeatureAssemblyError("cross_asset_timeframe_policy_unsupported")
    groups = {}
    for timeframe, policy in sorted(policies.items()):
        if policy.timeframe != timeframe:
            raise FeatureAssemblyError("cross_asset_timeframe_policy_key_mismatch")
        rows = [item for item in snapshots if item.timeframe == timeframe]
        groups[timeframe] = align_cross_asset_snapshots(
            rows, required_assets=required_assets, as_of=as_of,
            policy=policy, anchor_asset=anchor_asset,
        )
    digest_payload = {
        "as_of": as_of.astimezone(timezone.utc).isoformat(),
        "groups": {timeframe: group.alignment_id for timeframe, group in sorted(groups.items())},
    }
    digest = sha256(json.dumps(digest_payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return AlignedMultiTimeframeAssetSet(as_of, groups, digest)


__all__ = [
    "CrossAssetAlignmentPolicy", "AlignedAssetSet", "AlignedMultiTimeframeAssetSet",
    "align_cross_asset_snapshots", "align_cross_asset_multi_timeframe_snapshots",
]
