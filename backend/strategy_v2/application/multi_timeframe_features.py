"""Point-in-time multi-timeframe feature assembly for native V2 evaluators.

The assembler accepts already-computed, source-backed feature snapshots. It does
not calculate indicators or fetch market data; its job is to enforce temporal
alignment, provenance, quality and explicit aliases without look-ahead leakage.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from types import MappingProxyType
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo


SUPPORTED_TIMEFRAMES = ("5m", "15m", "30m", "60m", "1d")
EXCHANGE_TZ = ZoneInfo("Asia/Shanghai")


def elapsed_market_age(as_of: datetime, observed_at: datetime, timeframe: str) -> timedelta:
    """Measure intraday freshness in trading time, excluding the lunch break.

    Cross-date ages remain wall-clock ages so a previous-session snapshot cannot
    be treated as fresh merely because the exchange was closed overnight.
    """
    age = as_of - observed_at
    if timeframe not in {"1m", "5m", "15m", "30m", "60m"}:
        return age
    end_local = as_of.astimezone(EXCHANGE_TZ)
    start_local = observed_at.astimezone(EXCHANGE_TZ)
    if start_local.date() != end_local.date():
        return age
    lunch_start = datetime.combine(start_local.date(), time(11, 30), tzinfo=EXCHANGE_TZ)
    lunch_end = datetime.combine(start_local.date(), time(13, 0), tzinfo=EXCHANGE_TZ)
    overlap_start = max(start_local, lunch_start)
    overlap_end = min(end_local, lunch_end)
    if overlap_end > overlap_start:
        age -= overlap_end - overlap_start
    return age


class FeatureAssemblyError(ValueError):
    """Raised when a multi-timeframe snapshot cannot be proven point-in-time safe."""


@dataclass(frozen=True, slots=True)
class FeatureSnapshot:
    asset_type: str
    symbol: str
    timeframe: str
    as_of: datetime
    bar_timestamp: datetime
    source: str
    source_revision: str
    price_basis: str
    closed_bar: bool
    values: Mapping[str, Any]
    feature_validity: Mapping[str, bool]
    feature_fresh: Mapping[str, bool]
    feature_warmup_complete: Mapping[str, bool]
    feature_provenance: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.timeframe not in SUPPORTED_TIMEFRAMES:
            raise FeatureAssemblyError(f"unsupported_timeframe:{self.timeframe}")
        if self.asset_type not in {"bond", "stock", "index", "sector"}:
            raise FeatureAssemblyError(f"unsupported_asset_type:{self.asset_type}")
        if not isinstance(self.closed_bar, bool):
            raise FeatureAssemblyError("closed_bar_must_be_boolean")
        if not self.asset_type or not self.symbol:
            raise FeatureAssemblyError("asset_identity_missing")
        for name, stamp in (("as_of", self.as_of), ("bar_timestamp", self.bar_timestamp)):
            if not isinstance(stamp, datetime) or stamp.tzinfo is None or stamp.utcoffset() is None:
                raise FeatureAssemblyError(f"timezone_missing:{name}")
        if self.bar_timestamp > self.as_of:
            raise FeatureAssemblyError("future_bar")
        if not self.source or not self.source_revision or not self.price_basis:
            raise FeatureAssemblyError("provenance_missing")
        if not isinstance(self.values, Mapping):
            raise FeatureAssemblyError("values_must_be_mapping")
        for quality_name in ("feature_validity", "feature_fresh", "feature_warmup_complete"):
            quality = getattr(self, quality_name)
            if not isinstance(quality, Mapping):
                raise FeatureAssemblyError(f"{quality_name}_missing")
            if any(key not in self.values for key in quality):
                raise FeatureAssemblyError(f"{quality_name}_references_unknown_feature")
        if any(key not in self.values for key in self.feature_provenance):
            raise FeatureAssemblyError("feature_provenance_references_unknown_feature")
        if set(self.feature_provenance) != set(self.values):
            stamp = self.bar_timestamp.astimezone(timezone.utc).isoformat()
            completed = {
                key: {
                    "asset_type": self.asset_type, "symbol": self.symbol,
                    "timeframe": self.timeframe, "bar_timestamp": stamp,
                    "source": self.source, "source_revision": self.source_revision,
                    "price_basis": self.price_basis,
                }
                for key in self.values if key not in self.feature_provenance
            }
            object.__setattr__(self, "feature_provenance", {
                **completed, **dict(self.feature_provenance)
            })
        for quality_name in ("feature_validity", "feature_fresh", "feature_warmup_complete"):
            quality = dict(getattr(self, quality_name))
            if any(not isinstance(value, bool) for value in quality.values()):
                raise FeatureAssemblyError(f"{quality_name}_values_must_be_boolean")
            object.__setattr__(self, quality_name, MappingProxyType(quality))
        provenance = {}
        for key, value in self.feature_provenance.items():
            if not isinstance(value, Mapping):
                raise FeatureAssemblyError("feature_provenance_values_must_be_mappings")
            provenance[key] = MappingProxyType(dict(value))
        object.__setattr__(self, "values", MappingProxyType(dict(self.values)))
        object.__setattr__(self, "feature_provenance", MappingProxyType(provenance))


@dataclass(frozen=True, slots=True)
class FeatureAlias:
    """Map one evaluator-facing feature to one source snapshot feature."""

    output_key: str
    asset_type: str
    symbol: str
    timeframe: str
    source_key: str

    def __post_init__(self) -> None:
        if not all((self.output_key, self.asset_type, self.symbol, self.source_key)):
            raise FeatureAssemblyError("alias_identity_missing")
        if self.timeframe not in SUPPORTED_TIMEFRAMES:
            raise FeatureAssemblyError(f"unsupported_alias_timeframe:{self.timeframe}")


@dataclass(frozen=True, slots=True)
class AssemblyPolicy:
    required_timeframes: tuple[str, ...] = ("5m", "15m", "30m", "1d")
    max_age: Mapping[str, timedelta] | None = None
    require_closed_bars: bool = True
    require_same_as_of: bool = True

    def __post_init__(self) -> None:
        if (not self.required_timeframes
                or any(x not in SUPPORTED_TIMEFRAMES for x in self.required_timeframes)
                or len(set(self.required_timeframes)) != len(self.required_timeframes)):
            raise FeatureAssemblyError("invalid_required_timeframes")
        if not isinstance(self.require_closed_bars, bool) or not isinstance(self.require_same_as_of, bool):
            raise FeatureAssemblyError("assembly_policy_flags_must_be_boolean")
        if self.max_age is not None:
            for timeframe, age in self.max_age.items():
                if timeframe not in SUPPORTED_TIMEFRAMES or age.total_seconds() < 0:
                    raise FeatureAssemblyError("invalid_max_age_policy")


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def assemble_multi_timeframe_features(
    snapshots: Sequence[FeatureSnapshot],
    aliases: Sequence[FeatureAlias],
    *,
    as_of: datetime,
    policy: AssemblyPolicy | None = None,
    primary_timeframe: str = "5m",
    primary_asset_type: str | None = None,
    primary_symbol: str | None = None,
) -> dict[str, Any]:
    """Assemble one immutable-in-meaning feature view for a single decision time.

    A snapshot is accepted only when its as_of exactly matches the requested
    decision time (unless policy disables that check), its bar is not in the
    future, and its age is within the configured timeframe limit. Alias quality
    is copied from the originating feature, never inferred from sibling fields.
    """
    policy = policy or AssemblyPolicy()
    if not aliases:
        raise FeatureAssemblyError("feature_aliases_empty")
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise FeatureAssemblyError("decision_as_of_timezone_missing")
    if primary_timeframe not in SUPPORTED_TIMEFRAMES:
        raise FeatureAssemblyError("invalid_primary_timeframe")

    by_key: dict[tuple[str, str, str], FeatureSnapshot] = {}
    by_timeframe: dict[str, list[FeatureSnapshot]] = {}
    for snapshot in snapshots:
        key = (snapshot.asset_type, snapshot.symbol, snapshot.timeframe)
        if key in by_key:
            existing = by_key[key]
            if existing is snapshot or existing == snapshot:
                raise FeatureAssemblyError(f"duplicate_snapshot:{key}")
            overlap = set(existing.values) & set(snapshot.values)
            if overlap:
                raise FeatureAssemblyError(f"duplicate_snapshot_features:{key}:{sorted(overlap)}")
            if existing.as_of != snapshot.as_of:
                raise FeatureAssemblyError(f"duplicate_snapshot_as_of_mismatch:{key}")
            if policy.require_closed_bars and not snapshot.closed_bar:
                raise FeatureAssemblyError(f"bar_not_closed:{snapshot.asset_type}:{snapshot.timeframe}")
            duplicate_max_age = (policy.max_age or {}).get(snapshot.timeframe)
            if duplicate_max_age is not None and elapsed_market_age(as_of, snapshot.bar_timestamp, snapshot.timeframe) > duplicate_max_age:
                raise FeatureAssemblyError(f"snapshot_stale:{snapshot.asset_type}:{snapshot.timeframe}")
            by_key[key] = FeatureSnapshot(
                asset_type=snapshot.asset_type, symbol=snapshot.symbol,
                timeframe=snapshot.timeframe, as_of=snapshot.as_of,
                bar_timestamp=max(existing.bar_timestamp, snapshot.bar_timestamp),
                source="multi_source", source_revision="|".join(sorted({
                    existing.source_revision, snapshot.source_revision
                })), price_basis="mixed" if existing.price_basis != snapshot.price_basis else snapshot.price_basis,
                closed_bar=existing.closed_bar and snapshot.closed_bar,
                values={**existing.values, **snapshot.values},
                feature_validity={**existing.feature_validity, **snapshot.feature_validity},
                feature_fresh={**existing.feature_fresh, **snapshot.feature_fresh},
                feature_warmup_complete={**existing.feature_warmup_complete, **snapshot.feature_warmup_complete},
                feature_provenance={**existing.feature_provenance, **snapshot.feature_provenance},
            )
            continue
        if policy.require_same_as_of and snapshot.as_of != as_of:
            raise FeatureAssemblyError(f"snapshot_as_of_mismatch:{snapshot.asset_type}:{snapshot.timeframe}")
        if snapshot.bar_timestamp > as_of:
            raise FeatureAssemblyError(f"future_bar:{snapshot.asset_type}:{snapshot.timeframe}")
        if policy.require_closed_bars and not snapshot.closed_bar:
            raise FeatureAssemblyError(f"bar_not_closed:{snapshot.asset_type}:{snapshot.timeframe}")
        max_age = (policy.max_age or {}).get(snapshot.timeframe)
        if max_age is not None and elapsed_market_age(as_of, snapshot.bar_timestamp, snapshot.timeframe) > max_age:
            raise FeatureAssemblyError(f"snapshot_stale:{snapshot.asset_type}:{snapshot.timeframe}")
        by_key[key] = snapshot
        by_timeframe.setdefault(snapshot.timeframe, []).append(snapshot)

    by_timeframe = {}
    for item in by_key.values():
        by_timeframe.setdefault(item.timeframe, []).append(item)
    missing = [tf for tf in policy.required_timeframes if tf not in by_timeframe]
    if missing:
        raise FeatureAssemblyError("required_timeframes_missing:" + ",".join(missing))
    if (primary_asset_type is None) != (primary_symbol is None):
        raise FeatureAssemblyError("primary_asset_identity_incomplete")
    primary = by_timeframe.get(primary_timeframe, [])
    if not primary:
        raise FeatureAssemblyError(f"primary_timeframe_missing:{primary_timeframe}")
    if primary_asset_type is not None and primary_symbol is not None:
        primary_latest = by_key.get((primary_asset_type, primary_symbol, primary_timeframe))
        if primary_latest is None:
            raise FeatureAssemblyError(
                f"primary_snapshot_missing:{primary_asset_type}:{primary_symbol}:{primary_timeframe}"
            )
    else:
        primary_latest = max(primary, key=lambda item: item.bar_timestamp)
    for snapshot in by_key.values():
        if snapshot.bar_timestamp > primary_latest.bar_timestamp:
            raise FeatureAssemblyError(
                f"snapshot_after_primary_decision_bar:{snapshot.asset_type}:{snapshot.timeframe}"
            )

    output: dict[str, Any] = {}
    validity: dict[str, bool] = {}
    freshness: dict[str, bool] = {}
    warmup: dict[str, bool] = {}
    provenance: dict[str, dict[str, Any]] = {}

    for alias in aliases:
        snapshot = by_key.get((alias.asset_type, alias.symbol, alias.timeframe))
        if snapshot is None:
            raise FeatureAssemblyError(
                f"alias_snapshot_missing:{alias.asset_type}:{alias.timeframe}:{alias.output_key}"
            )
        if alias.source_key not in snapshot.values:
            raise FeatureAssemblyError(f"alias_source_missing:{alias.output_key}:{alias.source_key}")
        if alias.output_key in output:
            raise FeatureAssemblyError(f"duplicate_alias_output:{alias.output_key}")
        feature_provenance = snapshot.feature_provenance.get(alias.source_key, {})
        from datetime import datetime as dt
        feature_stamp_raw = feature_provenance.get("bar_timestamp")
        try:
            feature_stamp = dt.fromisoformat(str(feature_stamp_raw).replace("Z", "+00:00")) if feature_stamp_raw else snapshot.bar_timestamp
        except ValueError as exc:
            raise FeatureAssemblyError(f"feature_timestamp_invalid:{alias.output_key}") from exc
        if feature_stamp.tzinfo is None or feature_stamp > as_of:
            raise FeatureAssemblyError(f"feature_point_in_time_invalid:{alias.output_key}")
        if feature_stamp > primary_latest.bar_timestamp:
            raise FeatureAssemblyError(f"feature_after_primary_decision_bar:{alias.output_key}")
        max_age = (policy.max_age or {}).get(alias.timeframe)
        if max_age is not None and elapsed_market_age(as_of, feature_stamp, alias.timeframe) > max_age:
            raise FeatureAssemblyError(f"feature_stale:{alias.output_key}:{alias.timeframe}")
        output[alias.output_key] = snapshot.values[alias.source_key]
        validity[alias.output_key] = snapshot.feature_validity.get(alias.source_key) is True
        freshness[alias.output_key] = snapshot.feature_fresh.get(alias.source_key) is True
        warmup[alias.output_key] = snapshot.feature_warmup_complete.get(alias.source_key) is True
        provenance[alias.output_key] = {
            "asset_type": snapshot.asset_type,
            "symbol": snapshot.symbol,
            "timeframe": snapshot.timeframe,
            **dict(snapshot.feature_provenance.get(alias.source_key, {})),
            "asset_type": snapshot.asset_type,
            "symbol": snapshot.symbol,
            "timeframe": snapshot.timeframe,
            "bar_timestamp": snapshot.feature_provenance.get(alias.source_key, {}).get("bar_timestamp", _iso(snapshot.bar_timestamp)),
            "source": snapshot.feature_provenance.get(alias.source_key, {}).get("source", snapshot.source),
            "source_revision": snapshot.feature_provenance.get(alias.source_key, {}).get("source_revision", snapshot.source_revision),
            "price_basis": snapshot.feature_provenance.get(alias.source_key, {}).get("price_basis", snapshot.price_basis),
        }

    all_sources = sorted({
        f"{s.asset_type}:{s.symbol}:{s.timeframe}:{s.source_revision}" for s in snapshots
    })
    output["__meta__"] = {
        "source": "multi_timeframe_feature_assembler",
        "source_revision": "|".join(all_sources),
        "price_basis": primary_latest.price_basis,
        "timeframe": primary_timeframe,
        "bar_timestamp": _iso(primary_latest.bar_timestamp),
        "as_of": _iso(as_of),
        "closed_bar": all(s.closed_bar for s in snapshots),
        "fresh": bool(freshness) and all(freshness.values()),
        "validity": "valid" if all(validity.values()) else "invalid",
        "warmup_complete": all(warmup.values()),
        "feature_validity": validity,
        "feature_fresh": freshness,
        "feature_warmup_complete": warmup,
        "feature_provenance": provenance,
        "timeframes": {
            timeframe: {
                "bar_timestamp": _iso(max(rows, key=lambda item: item.bar_timestamp).bar_timestamp),
                "snapshot_count": len(rows),
                "sources": sorted({f"{row.asset_type}:{row.symbol}:{row.source_revision}" for row in rows}),
            }
            for timeframe, rows in sorted(by_timeframe.items())
        },
    }
    return output
