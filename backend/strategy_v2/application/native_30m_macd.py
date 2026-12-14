"""Point-in-time 30m trend features for the V1 staged MACD exit policy."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
from typing import Sequence

from backend.strategy_v2.indicators import Bar
from .native_price_features import NativePriceFeatureError, _validate_bars, EXCHANGE_TZ


def aggregate_completed_30m_from_5m(
    bars_5m: Sequence[Bar], *, as_of: datetime,
) -> tuple[Bar, ...]:
    """Aggregate only complete six-bar 30m buckets within each A-share session."""
    rows = _validate_bars(bars_5m, as_of=as_of, timeframe="5m")
    sessions: dict[datetime, list[Bar]] = {}
    for bar in rows:
        local = bar.timestamp.astimezone(EXCHANGE_TZ)
        minute = local.hour * 60 + local.minute
        if 575 <= minute <= 690:
            start = 570
        elif 785 <= minute <= 900:
            start = 780
        else:
            continue
        elapsed = minute - start
        bucket_index = (elapsed - 1) // 30
        bucket_end_minute = start + (bucket_index + 1) * 30
        end_hour, end_minute = divmod(bucket_end_minute, 60)
        bucket_end = local.replace(hour=end_hour, minute=end_minute, second=0, microsecond=0)
        if bucket_end <= as_of.astimezone(EXCHANGE_TZ):
            sessions.setdefault(bucket_end, []).append(bar)

    output: list[Bar] = []
    for end, group in sorted(sessions.items()):
        if len(group) != 6:
            continue
        minutes = [item.timestamp.astimezone(EXCHANGE_TZ).hour * 60
                   + item.timestamp.astimezone(EXCHANGE_TZ).minute for item in group]
        if any(minutes[i + 1] - minutes[i] != 5 for i in range(5)):
            continue
        output.append(Bar(
            timestamp=end, open=float(group[0].open),
            high=float(max(item.high for item in group)),
            low=float(min(item.low for item in group)),
            close=float(group[-1].close),
            volume=float(sum(item.volume for item in group)), is_closed=True,
        ))
    return tuple(output)


def _macd_min_periods(close: Sequence[float], fast: int, slow: int, signal: int):
    """Match strategy_sell_policy._macd including EMA min_periods warm-up."""
    if len(close) < slow + signal:
        return None
    fast_alpha, slow_alpha, signal_alpha = 2 / (fast + 1), 2 / (slow + 1), 2 / (signal + 1)
    fast_values: list[float] = []
    slow_values: list[float] = []
    dif: list[float | None] = []
    dea: list[float | None] = []
    hist: list[float | None] = []
    for i, value in enumerate(close):
        fast_values.append(value if i == 0 else fast_values[-1] + fast_alpha * (value - fast_values[-1]))
        slow_values.append(value if i == 0 else slow_values[-1] + slow_alpha * (value - slow_values[-1]))
        d = fast_values[-1] - slow_values[-1] if i >= fast - 1 and i >= slow - 1 else None
        dif.append(d)
        if d is None:
            dea.append(None)
            hist.append(None)
            continue
        previous_dea = next((x for x in reversed(dea) if x is not None), None)
        # pandas ewm(span=signal, adjust=False, min_periods=signal) seeds at first valid DIF.
        dea_value = d if previous_dea is None else previous_dea + signal_alpha * (d - previous_dea)
        valid_signal_count = sum(x is not None for x in dif[:i + 1])
        if valid_signal_count < signal:
            dea.append(None)
            hist.append(None)
        else:
            dea.append(dea_value)
            hist.append(2.0 * (d - dea_value))
    return dif, dea, hist


def derive_30m_macd_exit_features(
    *, bond_5m_bars: Sequence[Bar], as_of: datetime,
    source: str, source_revision: str, price_basis: str,
    fast: int = 12, slow: int = 26, signal: int = 9,
    max_age: timedelta = timedelta(minutes=35),
) -> dict:
    """Expose 30m DIF/DEA cross and negative histogram weakening for staged exits."""
    if not all(isinstance(x, str) and x.strip() for x in (source, source_revision, price_basis)):
        raise NativePriceFeatureError("30m_macd_provenance_missing")
    if (fast, slow, signal) != (12, 26, 9):
        raise NativePriceFeatureError("v1_macd_parameters_are_fixed")
    bars = aggregate_completed_30m_from_5m(bond_5m_bars, as_of=as_of)
    if len(bars) < 36:
        raise NativePriceFeatureError("30m_macd_warmup_incomplete")
    if as_of - bars[-1].timestamp > max_age:
        raise NativePriceFeatureError("30m_latest_bar_stale")
    series = _macd_min_periods(tuple(float(item.close) for item in bars), fast, slow, signal)
    if series is None:
        raise NativePriceFeatureError("30m_macd_warmup_incomplete")
    dif, dea, hist = series
    valid = [(d, e, h) for d, e, h in zip(dif, dea, hist) if d is not None and e is not None and h is not None]
    if len(valid) < 2:
        raise NativePriceFeatureError("30m_macd_signal_warmup_incomplete")
    prev_dif, prev_dea, prev_hist = valid[-2]
    cur_dif, cur_dea, cur_hist = valid[-1]
    dead_cross = prev_dif >= prev_dea and cur_dif < cur_dea
    hist_weakening = cur_hist < prev_hist and cur_hist < 0
    values = {
        "dif30": float(cur_dif), "dea30": float(cur_dea),
        "prev_dif30": float(prev_dif), "prev_dea30": float(prev_dea),
        "hist30": float(cur_hist), "prev_hist30": float(prev_hist),
        "trend_dead_cross30": bool(dead_cross),
        "trend_hist_weakening30": bool(hist_weakening),
    }
    if not all(math.isfinite(v) if isinstance(v, float) else isinstance(v, bool) for v in values.values()):
        raise NativePriceFeatureError("30m_macd_non_finite")
    stamp = bars[-1].timestamp.astimezone(timezone.utc).isoformat()
    validity = {key: True for key in values}
    return {
        **values,
        "__meta__": {
            "source": source, "source_revision": source_revision,
            "price_basis": price_basis, "asset_type": "bond", "timeframe": "30m",
            "bar_timestamp": stamp, "as_of": as_of.astimezone(timezone.utc).isoformat(),
            "closed_bar": True, "fresh": True, "validity": "valid",
            "warmup_complete": True, "feature_validity": validity,
            "feature_fresh": {key: True for key in values},
            "feature_warmup_complete": {key: True for key in values},
            "feature_provenance": {
                key: {"asset_type": "bond", "timeframe": "30m", "bar_timestamp": stamp,
                      "source": source, "source_revision": source_revision,
                      "price_basis": price_basis}
                for key in values
            },
        },
    }
