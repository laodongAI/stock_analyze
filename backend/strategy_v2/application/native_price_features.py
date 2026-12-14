"""Point-in-time V1-compatible price and volume features from completed OHLCV bars."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
from statistics import median
from typing import Sequence
from zoneinfo import ZoneInfo

from backend.strategy_v2.indicators import Bar


EXCHANGE_TZ = ZoneInfo("Asia/Shanghai")


class NativePriceFeatureError(ValueError):
    pass


def _validate_bars(bars: Sequence[Bar], *, as_of: datetime, timeframe: str) -> tuple[Bar, ...]:
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise NativePriceFeatureError("as_of_timezone_missing")
    rows = tuple(bars)
    if not rows:
        raise NativePriceFeatureError(f"{timeframe}_bars_missing")
    if any(not isinstance(bar, Bar) for bar in rows):
        raise NativePriceFeatureError(f"{timeframe}_bar_type_invalid")
    if any(not bar.is_closed for bar in rows):
        raise NativePriceFeatureError(f"{timeframe}_forming_bar_not_supported")
    if any(bar.timestamp > as_of for bar in rows):
        raise NativePriceFeatureError(f"{timeframe}_future_bar")
    if any(rows[i].timestamp >= rows[i + 1].timestamp for i in range(len(rows) - 1)):
        raise NativePriceFeatureError(f"{timeframe}_bars_not_strictly_ordered")
    return rows


def _is_v1_session_bar(bar: Bar) -> bool:
    local = bar.timestamp.astimezone(EXCHANGE_TZ)
    end_mod = local.hour * 60 + local.minute
    start_mod = end_mod - 5
    return ((570 <= start_mod and end_mod <= 690)
            or (780 <= start_mod and end_mod <= 900))


def _v1_volume_ratios(bars: Sequence[Bar], *, trusted: bool) -> tuple[float | None, ...]:
    """V1 _slot_vol_ratio then _roll_vol_ratio fallback, using prior bars only."""
    if not trusted:
        return tuple(None for _ in bars)
    by_slot: dict[int, list[float]] = {}
    volumes: list[float] = []
    ratios: list[float | None] = []
    for bar in bars:
        local = bar.timestamp.astimezone(EXCHANGE_TZ)
        slot = local.hour * 60 + local.minute
        same_slot = by_slot.get(slot, [])[-5:]
        base = median(same_slot) if len(same_slot) >= 2 else None
        if base is None:
            prior = volumes[-20:]
            base = median(prior) if len(prior) >= 8 else None
        ratio = (float(bar.volume) / base) if base is not None and base > 0 else None
        ratios.append(ratio if ratio is not None and math.isfinite(ratio) else None)
        by_slot.setdefault(slot, []).append(float(bar.volume))
        volumes.append(float(bar.volume))
    return tuple(ratios)


def derive_price_structure_features(
    *,
    bond_5m_bars: Sequence[Bar],
    bond_15m_bars: Sequence[Bar],
    as_of: datetime,
    source: str,
    source_revision: str,
    price_basis: str,
    volume_trusted: bool = False,
    max_age_5m: timedelta = timedelta(minutes=8),
    max_age_15m: timedelta = timedelta(minutes=20),
    breakout_lookback: int = 8,
    support_lookback: int = 1,
) -> dict:
    """Derive completed-bar price structure with V1 window/denominator semantics.

    V1 c15_ret is close/open-1; c15_mid is (open+close)/2; breakout_high is
    max(high.shift(1).rolling(8)); c15_low_prev is the immediately prior 15m low.
    Volume ratios use the prior five same-clock-slot bars' median (minimum two),
    falling back to the prior 20-bar rolling median (minimum eight). No current
    bar volume enters its own denominator.
    """
    if not all(isinstance(value, str) and value.strip() for value in (
        source, source_revision, price_basis,
    )):
        raise NativePriceFeatureError("price_feature_provenance_missing")
    if not isinstance(volume_trusted, bool):
        raise NativePriceFeatureError("volume_trusted_must_be_boolean")
    if breakout_lookback != 8 or support_lookback != 1:
        raise NativePriceFeatureError("v1_price_window_policy_is_fixed")
    if max_age_5m.total_seconds() < 0 or max_age_15m.total_seconds() < 0:
        raise NativePriceFeatureError("max_age_must_be_non_negative")
    five = _validate_bars(bond_5m_bars, as_of=as_of, timeframe="5m")
    fifteen = _validate_bars(bond_15m_bars, as_of=as_of, timeframe="15m")
    latest5, latest15 = five[-1], fifteen[-1]
    if as_of - latest5.timestamp > max_age_5m:
        raise NativePriceFeatureError("5m_latest_bar_stale")
    if as_of - latest15.timestamp > max_age_15m:
        raise NativePriceFeatureError("15m_latest_bar_stale")
    if len(five) < 2:
        raise NativePriceFeatureError("5m_previous_bar_required")
    if len(fifteen) < 21:
        raise NativePriceFeatureError("15m_price_structure_warmup_incomplete")

    previous15 = fifteen[-2]
    before_previous15 = fifteen[-3]
    prior_breakout = fifteen[-9:-1]
    ma5_window = fifteen[-5:]
    ma20_window = fifteen[-20:]
    if min(latest15.open, previous15.open, before_previous15.open) <= 0:
        raise NativePriceFeatureError("invalid_open_for_return")
    ratio5 = _v1_volume_ratios(five, trusted=volume_trusted)
    ratio15 = _v1_volume_ratios(fifteen, trusted=volume_trusted)

    values = {
        "c15_close": float(latest15.close),
        "c15_open": float(latest15.open),
        "c15_close_prev": float(previous15.close),
        "c15_ret": float(latest15.close / latest15.open - 1.0),
        "c15_ret_prev": float(previous15.close / previous15.open - 1.0),
        "c15_mid": float((latest15.open + latest15.close) / 2.0),
        "c15_mid_prev": float((previous15.open + previous15.close) / 2.0),
        "c15_ma5": float(sum(bar.close for bar in ma5_window) / len(ma5_window)),
        "c15_ma20": float(sum(bar.close for bar in ma20_window) / len(ma20_window)),
        "c15_breakout_high": float(max(bar.high for bar in prior_breakout)),
        "c15_low_prev": float(previous15.low),
        "c15_age": float((as_of - latest15.timestamp).total_seconds() / 60.0),
        "c15_vr": ratio15[-1],
        "c15_vr_prev": ratio15[-2],
        "open": float(latest5.open),
        "close": float(latest5.close),
        "low": float(latest5.low),
        "prev_close5": float(five[-2].close),
        "prev_low5": float(five[-2].low),
        "vr5": ratio5[-1],
    }
    if not all(value is None or math.isfinite(value) for value in values.values()):
        raise NativePriceFeatureError("derived_price_feature_non_finite")
    feature_keys = tuple(values)
    validity = {key: value is not None for key, value in values.items()}
    return {
        **values,
        "__meta__": {
            "source": source,
            "source_revision": source_revision,
            "price_basis": price_basis,
            "timeframe": "5m",
            "bar_timestamp": latest5.timestamp.astimezone(timezone.utc).isoformat(),
            "as_of": as_of.astimezone(timezone.utc).isoformat(),
            "closed_bar": True,
            "fresh": True,
            "validity": "valid" if all(validity.values()) else "partial",
            "warmup_complete": len(fifteen) >= 21 and len(five) >= 2,
            "feature_validity": validity,
            "feature_fresh": {key: True for key in feature_keys},
            "feature_warmup_complete": {
                key: validity[key] for key in feature_keys
            },
            "feature_provenance": {
                key: {
                    "asset_type": "bond",
                    "timeframe": "15m" if key.startswith("c15_") else "5m",
                    "bar_timestamp": (
                        latest15.timestamp.astimezone(timezone.utc).isoformat()
                        if key.startswith("c15_") else latest5.timestamp.astimezone(timezone.utc).isoformat()
                    ),
                    "source": source,
                    "source_revision": source_revision,
                    "price_basis": price_basis,
                }
                for key in feature_keys
            },
        },
    }


def aggregate_completed_15m_from_5m(
    bars_5m: Sequence[Bar],
    *,
    as_of: datetime,
) -> tuple[Bar, ...]:
    """Reproduce V1 _bucket_end/_aggregate_15m grouping from completed 5m bars."""
    rows = _validate_bars(bars_5m, as_of=as_of, timeframe="5m")
    rows = tuple(bar for bar in rows if _is_v1_session_bar(bar))
    if not rows:
        raise NativePriceFeatureError("v1_continuous_session_bars_missing")
    groups: dict[datetime, list[Bar]] = {}
    for bar in rows:
        local = bar.timestamp.astimezone(EXCHANGE_TZ)
        adjusted = local - timedelta(seconds=1)
        bucket_start = adjusted.replace(
            minute=(adjusted.minute // 15) * 15, second=0, microsecond=0
        )
        bucket_end = bucket_start + timedelta(minutes=15)
        if bucket_end <= as_of.astimezone(EXCHANGE_TZ):
            groups.setdefault(bucket_end, []).append(bar)
    result = []
    for bucket_end, group in sorted(groups.items()):
        result.append(Bar(
            timestamp=bucket_end,
            open=float(group[0].open),
            high=float(max(item.high for item in group)),
            low=float(min(item.low for item in group)),
            close=float(group[-1].close),
            volume=float(sum(item.volume for item in group)),
            is_closed=True,
        ))
    return tuple(result)


def derive_price_structure_features_from_5m(
    *,
    bond_5m_bars: Sequence[Bar],
    as_of: datetime,
    source: str,
    source_revision: str,
    price_basis: str,
    volume_trusted: bool = False,
    max_age_5m: timedelta = timedelta(minutes=8),
    max_age_15m: timedelta = timedelta(minutes=20),
) -> dict:
    """V1-compatible wrapper: aggregate 15m bars from the same 5m point-in-time set."""
    session_bars = tuple(
        bar for bar in _validate_bars(bond_5m_bars, as_of=as_of, timeframe="5m")
        if _is_v1_session_bar(bar)
    )
    completed_15m = aggregate_completed_15m_from_5m(session_bars, as_of=as_of)
    return derive_price_structure_features(
        bond_5m_bars=session_bars,
        bond_15m_bars=completed_15m,
        as_of=as_of,
        source=source,
        source_revision=source_revision,
        price_basis=price_basis,
        volume_trusted=volume_trusted,
        max_age_5m=max_age_5m,
        max_age_15m=max_age_15m,
    )
