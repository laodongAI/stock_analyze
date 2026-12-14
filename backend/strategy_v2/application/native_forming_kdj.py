"""V1-compatible forming-15m KDJ from completed 5m decision bars."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
from typing import Sequence
from zoneinfo import ZoneInfo

from backend.strategy_v2.indicators import Bar
from .native_price_features import (
    EXCHANGE_TZ,
    NativePriceFeatureError,
    _validate_bars,
    _is_v1_session_bar,
    aggregate_completed_15m_from_5m,
)


def _bucket_end(timestamp: datetime) -> datetime:
    local = timestamp.astimezone(EXCHANGE_TZ)
    adjusted = local - timedelta(seconds=1)
    start = adjusted.replace(
        minute=(adjusted.minute // 15) * 15, second=0, microsecond=0
    )
    return start + timedelta(minutes=15)


def _kdj_series(bars: Sequence[Bar]) -> tuple[tuple[float, ...], tuple[float, ...], tuple[float, ...]]:
    k_values: list[float] = []
    d_values: list[float] = []
    j_values: list[float] = []
    for index, bar in enumerate(bars):
        window = bars[max(0, index - 8):index + 1]
        low = min(item.low for item in window)
        high = max(item.high for item in window)
        rsv = (bar.close - low) / (high - low) * 100.0 if high != low else 50.0
        if not k_values:
            k = rsv
            d = rsv
        else:
            previous_k = k_values[-1]
            previous_d = d_values[-1]
            k = previous_k + (rsv - previous_k) / 3.0
            d = previous_d + (k - previous_d) / 3.0
        k_values.append(k)
        d_values.append(d)
        j_values.append(3.0 * k - 2.0 * d)
    return tuple(k_values), tuple(d_values), tuple(j_values)


def derive_v1_forming_15m_kdj(
    *,
    bond_5m_bars: Sequence[Bar],
    as_of: datetime,
    source: str,
    source_revision: str,
    price_basis: str,
) -> dict:
    """Produce V1 j15l/k15l/d15l and completed c15_* KDJ values at one 5m decision.

    PRE and POST values are derived from the prior completed 15m KDJ state plus
    the current bucket's partial 5m OHLC. AT uses the just-completed 15m bar.
    The current forming bucket is never included in completed-history indicators.
    """
    rows = tuple(
        bar for bar in _validate_bars(bond_5m_bars, as_of=as_of, timeframe="5m")
        if _is_v1_session_bar(bar)
    )
    if len(rows) < 30:
        raise NativePriceFeatureError("v1_decision_frame_requires_30_completed_5m_bars")
    if not all(isinstance(item, str) and item.strip() for item in (
        source, source_revision, price_basis,
    )):
        raise NativePriceFeatureError("forming_kdj_provenance_missing")
    latest = rows[-1]
    current_bucket_end = _bucket_end(latest.timestamp)
    at_node = latest.timestamp.astimezone(EXCHANGE_TZ) == current_bucket_end
    mod = latest.timestamp.astimezone(EXCHANGE_TZ).hour * 60 + latest.timestamp.astimezone(EXCHANGE_TZ).minute
    slot = mod % 15
    phase = "AT" if slot == 0 else "POST" if slot == 5 else "PRE"
    if at_node:
        completed = aggregate_completed_15m_from_5m(rows, as_of=as_of)
        if not completed or completed[-1].timestamp != current_bucket_end:
            raise NativePriceFeatureError("forming_kdj_completed_15m_bar_missing")
        previous_completed = completed[:-1]
        current_completed = completed[-1]
        if not previous_completed:
            raise NativePriceFeatureError("forming_kdj_previous_completed_15m_missing")
        all_k, all_d, all_j = _kdj_series(completed)
        current_k, current_d, current_j = all_k[-1], all_d[-1], all_j[-1]
        previous_k, previous_d, previous_j = all_k[-2], all_d[-2], all_j[-2]
        forming_count = 0
        forming_close = None
    else:
        previous_completed = aggregate_completed_15m_from_5m(rows, as_of=latest.timestamp)
        if not previous_completed:
            raise NativePriceFeatureError("forming_kdj_previous_completed_15m_missing")
        all_k, all_d, all_j = _kdj_series(previous_completed)
        previous_k, previous_d, previous_j = all_k[-1], all_d[-1], all_j[-1]
        bucket_rows = [bar for bar in rows if _bucket_end(bar.timestamp) == current_bucket_end]
        if not bucket_rows:
            raise NativePriceFeatureError("forming_kdj_current_bucket_missing")
        forming_high = max(bar.high for bar in bucket_rows)
        forming_low = min(bar.low for bar in bucket_rows)
        forming_close = float(bucket_rows[-1].close)
        prior_window = previous_completed[-8:]
        ll = min(min(bar.low for bar in prior_window), forming_low)
        hh = max(max(bar.high for bar in prior_window), forming_high)
        rsv = (forming_close - ll) / (hh - ll) * 100.0 if hh != ll else 50.0
        current_k = previous_k + (rsv - previous_k) / 3.0
        current_d = previous_d + (current_k - previous_d) / 3.0
        current_j = 3.0 * current_k - 2.0 * current_d
        current_completed = previous_completed[-1]
        forming_count = len(bucket_rows)

    completed_for_c15 = completed if at_node else previous_completed
    c_k, c_d, c_j = _kdj_series(completed_for_c15)
    result = {
        "j15l": float(current_j),
        "k15l": float(current_k),
        "d15l": float(current_d),
        "j15l_prev": float(previous_j),
        "k15l_prev": float(previous_k),
        "d15l_prev": float(previous_d),
        "c15_j": float(c_j[-1]),
        "c15_k": float(c_k[-1]),
        "c15_d": float(c_d[-1]),
        "c15_j_prev": float(c_j[-2]) if len(c_j) >= 2 else None,
        "c15_k_prev": float(c_k[-2]) if len(c_k) >= 2 else None,
        "c15_d_prev": float(c_d[-2]) if len(c_d) >= 2 else None,
        "phase": phase,
        "mod": float(mod),
        "node_mod": float(mod + (5 if slot == 10 else -5 if slot == 5 else 0)),
        "f15_bars": float(forming_count),
        "f15_close": forming_close,
    }
    validity = {key: value is not None and (
        not isinstance(value, float) or math.isfinite(value)
    ) for key, value in result.items()}
    feature_timeframes = {key: ("15m" if key.startswith("c15_") else "5m") for key in result}
    feature_stamps = {
        key: (current_completed.timestamp if key.startswith("c15_") else latest.timestamp)
        .astimezone(timezone.utc).isoformat()
        for key in result
    }
    return {
        **result,
        "__meta__": {
            "source": source,
            "source_revision": source_revision,
            "price_basis": price_basis,
            "timeframe": "5m",
            "bar_timestamp": latest.timestamp.astimezone(timezone.utc).isoformat(),
            "as_of": as_of.astimezone(timezone.utc).isoformat(),
            "closed_bar": True,
            "fresh": True,
            "validity": "valid" if all(validity.values()) else "partial",
            "warmup_complete": True,
            "feature_validity": validity,
            "feature_fresh": {key: True for key in result},
            "feature_warmup_complete": dict(validity),
            "forming_15m": not at_node,
            "forming_15m_bucket_end": current_bucket_end.astimezone(timezone.utc).isoformat(),
            "completed_15m_bar_timestamp": current_completed.timestamp.astimezone(timezone.utc).isoformat(),
            "asset_type": "bond",
            "feature_provenance": {
                key: {"asset_type": "bond", "timeframe": feature_timeframes[key],
                      "bar_timestamp": feature_stamps[key], "source": source,
                      "source_revision": source_revision, "price_basis": price_basis}
                for key in result
            },
        },
    }
