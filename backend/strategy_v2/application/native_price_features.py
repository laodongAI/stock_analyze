"""Point-in-time price-structure features derived from completed OHLCV bars."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
from typing import Sequence

from backend.strategy_v2.indicators import Bar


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


def derive_price_structure_features(
    *,
    bond_5m_bars: Sequence[Bar],
    bond_15m_bars: Sequence[Bar],
    as_of: datetime,
    source: str,
    source_revision: str,
    price_basis: str,
    max_age_5m: timedelta = timedelta(minutes=8),
    max_age_15m: timedelta = timedelta(minutes=20),
    breakout_lookback: int = 20,
    support_lookback: int = 5,
) -> dict:
    """Derive evaluator price fields; all windows exclude future bars.

    Current-bar values are allowed only for completed bars. Breakout resistance
    and prior support are calculated from bars strictly before the current 15m
    bar. This function deliberately does not infer index regime, PRE phase,
    prior-session habits, or position PnL.
    """
    if not all(isinstance(value, str) and value.strip() for value in (
        source, source_revision, price_basis,
    )):
        raise NativePriceFeatureError("price_feature_provenance_missing")
    if breakout_lookback < 2 or support_lookback < 1:
        raise NativePriceFeatureError("invalid_price_feature_window")
    five = _validate_bars(bond_5m_bars, as_of=as_of, timeframe="5m")
    fifteen = _validate_bars(bond_15m_bars, as_of=as_of, timeframe="15m")
    latest5, latest15 = five[-1], fifteen[-1]
    if as_of - latest5.timestamp > max_age_5m:
        raise NativePriceFeatureError("5m_latest_bar_stale")
    if as_of - latest15.timestamp > max_age_15m:
        raise NativePriceFeatureError("15m_latest_bar_stale")
    if len(five) < 2:
        raise NativePriceFeatureError("5m_previous_bar_required")
    if len(fifteen) < max(21, breakout_lookback + 1, support_lookback + 1):
        raise NativePriceFeatureError("15m_price_structure_warmup_incomplete")
    if len(fifteen) < 3:
        raise NativePriceFeatureError("15m_return_history_incomplete")

    previous15 = fifteen[-2]
    before_previous15 = fifteen[-3]
    prior_breakout = fifteen[-(breakout_lookback + 1):-1]
    prior_support = fifteen[-(support_lookback + 1):-1]
    ma5_window = fifteen[-5:]
    ma20_window = fifteen[-20:]
    if latest15.close <= 0 or previous15.close <= 0 or before_previous15.close <= 0:
        raise NativePriceFeatureError("invalid_close_for_return")
    values = {
        "c15_close": float(latest15.close),
        "c15_open": float(latest15.open),
        "c15_close_prev": float(previous15.close),
        "c15_ret": float(latest15.close / previous15.close - 1.0),
        "c15_ret_prev": float(previous15.close / before_previous15.close - 1.0),
        "c15_mid": float((latest15.high + latest15.low) / 2.0),
        "c15_mid_prev": float((previous15.high + previous15.low) / 2.0),
        "c15_ma5": float(sum(bar.close for bar in ma5_window) / len(ma5_window)),
        "c15_ma20": float(sum(bar.close for bar in ma20_window) / len(ma20_window)),
        "c15_breakout_high": float(max(bar.high for bar in prior_breakout)),
        "c15_low_prev": float(min(bar.low for bar in prior_support)),
        "c15_age": float((as_of - latest15.timestamp).total_seconds() / 60.0),
        "open": float(latest5.open),
        "close": float(latest5.close),
        "low": float(latest5.low),
        "prev_close5": float(five[-2].close),
        "prev_low5": float(five[-2].low),
    }
    if not all(math.isfinite(value) for value in values.values()):
        raise NativePriceFeatureError("derived_price_feature_non_finite")
    feature_keys = tuple(values)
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
            "validity": "valid",
            "warmup_complete": True,
            "feature_validity": {key: True for key in feature_keys},
            "feature_fresh": {key: True for key in feature_keys},
            "feature_warmup_complete": {key: True for key in feature_keys},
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
