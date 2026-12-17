"""Point-in-time session and previous-session behavior features."""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
import math
from typing import Mapping, Sequence
from zoneinfo import ZoneInfo

from backend.strategy_v2.indicators import Bar
from .native_price_features import NativePriceFeatureError, _validate_bars

TZ = ZoneInfo("Asia/Shanghai")


def _minute_of_day(stamp: datetime) -> int:
    local = stamp.astimezone(TZ)
    return local.hour * 60 + local.minute


def _session_rows(rows: Sequence[Bar]) -> tuple[Bar, ...]:
    return tuple(
        bar for bar in rows
        if 570 <= (bar.timestamp.astimezone(TZ).hour * 60 + bar.timestamp.astimezone(TZ).minute) <= 690
        or 780 <= (bar.timestamp.astimezone(TZ).hour * 60 + bar.timestamp.astimezone(TZ).minute) <= 900
    )


def _day_return(current: Sequence[Bar], previous: Sequence[Bar]) -> float:
    if not current or not previous or previous[-1].close <= 0:
        raise NativePriceFeatureError("session_return_history_missing")
    return float(current[-1].close / previous[-1].close - 1.0)


def derive_session_features(
    *, bond_current_5m: Sequence[Bar], bond_previous_5m: Sequence[Bar],
    stock_current_5m: Sequence[Bar] | None = None,
    stock_previous_5m: Sequence[Bar] | None = None,
    index_current_5m: Sequence[Bar] | None = None,
    index_previous_5m: Sequence[Bar] | None = None,
    as_of: datetime, source: str, source_revision: str, price_basis: str,
    stock_source_info: Mapping[str, str] | None = None,
    index_source_info: Mapping[str, str] | None = None,
    max_age: timedelta = timedelta(minutes=8),
) -> dict:
    """Derive session returns and prior-day time-pattern inputs without future bars.

    The boolean habit flags are deliberately conservative binary observations.
    They are not claimed equivalent to every historical V1 habit heuristic until
    golden-vector comparison against the exact V1 call site is complete.
    """
    if not all(isinstance(x, str) and x.strip() for x in (source, source_revision, price_basis)):
        raise NativePriceFeatureError("session_feature_provenance_missing")
    current = _session_rows(_validate_bars(bond_current_5m, as_of=as_of, timeframe="5m"))
    previous = _session_rows(_validate_bars(bond_previous_5m, as_of=as_of, timeframe="previous_5m"))
    if not current or not previous:
        raise NativePriceFeatureError("bond_session_history_missing")
    if as_of - current[-1].timestamp > max_age:
        raise NativePriceFeatureError("bond_session_latest_bar_stale")
    # The caller supplies strictly prior-session bars; enforce temporal separation.
    if previous[-1].timestamp >= current[0].timestamp:
        raise NativePriceFeatureError("previous_session_not_before_current")
    if len(current) < 2 or len(previous) < 8:
        raise NativePriceFeatureError("session_behavior_warmup_incomplete")

    low_bar = min(previous, key=lambda item: item.low)
    high_bar = max(previous, key=lambda item: item.high)
    previous_morning = [bar for bar in previous if 630 <= _minute_of_day(bar.timestamp) <= 1100]
    previous_afternoon = [bar for bar in previous if 1300 <= _minute_of_day(bar.timestamp) <= 1345]
    late = [bar for bar in previous if _minute_of_day(bar.timestamp) >= 1400]
    afternoon_rebound_streak = 0
    for bar in reversed(previous_afternoon):
        if bar.close > bar.open:
            afternoon_rebound_streak += 1
        else:
            break
    morning_high = bool(
        previous_morning and high_bar in previous_morning
    )
    late_selloff_streak = 0
    for bar in reversed(late):
        if bar.close < bar.open:
            late_selloff_streak += 1
        else:
            break

    values: dict[str, float] = {
        "day_ret": _day_return(current, previous),
        "pd_low_mod": float(_minute_of_day(low_bar.timestamp)),
        "pd_high_mod": float(_minute_of_day(high_bar.timestamp)),
        "pd_pm_rebound_streak": float(afternoon_rebound_streak),
        "pd_morning_high": float(1 if morning_high else 0),
        "pd_late_selloff_streak": float(late_selloff_streak),
    }
    for prefix, now, prior in (
        ("stk_day_ret", stock_current_5m, stock_previous_5m),
        ("idx_day_ret", index_current_5m, index_previous_5m),
    ):
        if now is not None or prior is not None:
            if now is None or prior is None:
                raise NativePriceFeatureError(f"{prefix}_paired_session_missing")
            now_rows = _session_rows(_validate_bars(now, as_of=as_of, timeframe="5m"))
            prior_rows = _session_rows(_validate_bars(prior, as_of=as_of, timeframe="previous_5m"))
            if not now_rows or not prior_rows or prior_rows[-1].timestamp >= now_rows[0].timestamp:
                raise NativePriceFeatureError(f"{prefix}_session_order_invalid")
            values[prefix] = _day_return(now_rows, prior_rows)

    if not all(math.isfinite(value) for value in values.values()):
        raise NativePriceFeatureError("session_feature_non_finite")
    stamp = current[-1].timestamp.astimezone(timezone.utc).isoformat()
    keys = tuple(values)
    # These two streak heuristics are emitted as conservative research values,
    # but are not yet semantically equivalent to the V1 habit detectors.
    # Keep them visible while marking them invalid for executable decisions.
    validity = {key: True for key in keys}
    validity["pd_pm_rebound_streak"] = False
    validity["pd_late_selloff_streak"] = False
    asset_for = {key: "bond" for key in keys}
    for key in keys:
        if key == "stk_day_ret": asset_for[key] = "stock"
        elif key == "idx_day_ret": asset_for[key] = "index"
    info_for = {"bond": {"source": source, "source_revision": source_revision, "price_basis": price_basis},
                "stock": dict(stock_source_info or {}), "index": dict(index_source_info or {})}
    for asset in ("stock", "index"):
        if any(asset_for[key] == asset for key in keys) and not all(
            isinstance(info_for[asset].get(field), str) and info_for[asset][field].strip()
            for field in ("source", "source_revision", "price_basis")
        ):
            raise NativePriceFeatureError(f"{asset}_session_provenance_missing")
    return {
        **values,
        "__meta__": {
            "source": source, "source_revision": source_revision,
            "price_basis": price_basis, "asset_type": "bond",
            "timeframe": "5m", "bar_timestamp": stamp,
            "as_of": as_of.astimezone(timezone.utc).isoformat(),
            "closed_bar": True, "fresh": True, "validity": "valid" if all(validity.values()) else "partial",
            "warmup_complete": True,
            "feature_validity": validity,
            "feature_fresh": {key: True for key in keys},
            "feature_warmup_complete": {key: True for key in keys},
            "feature_provenance": {
                key: {"asset_type": asset_for[key], "timeframe": "5m",
                      "bar_timestamp": stamp, **info_for[asset_for[key]]}
                for key in keys
            },
            "semantic_status": "derived_conservative_not_yet_v1_parity",
        },
    }
