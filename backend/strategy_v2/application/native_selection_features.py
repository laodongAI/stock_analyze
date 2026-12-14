"""V1-compatible point-in-time selection factors from bond 5m history."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
from statistics import median
from typing import Sequence
from zoneinfo import ZoneInfo

from backend.strategy_v2.indicators import Bar
from .native_price_features import (
    NativePriceFeatureError, _validate_bars, _is_v1_session_bar,
    aggregate_completed_15m_from_5m,
)

TZ = ZoneInfo("Asia/Shanghai")


def derive_v1_selection_features(
    *, bond_5m_bars: Sequence[Bar], as_of: datetime,
    source: str, source_revision: str, price_basis: str,
) -> dict:
    """Match strategy_set_rules._selection_features for sel_amount5/sel_above_ratio/sel_hist_days."""
    if not all(isinstance(x, str) and x.strip() for x in (source, source_revision, price_basis)):
        raise NativePriceFeatureError("selection_feature_provenance_missing")
    rows = tuple(bar for bar in _validate_bars(
        bond_5m_bars, as_of=as_of, timeframe="5m"
    ) if _is_v1_session_bar(bar))
    if not rows:
        raise NativePriceFeatureError("selection_5m_history_missing")
    current_day = rows[-1].timestamp.astimezone(TZ).date()
    by_day: dict[object, list[Bar]] = {}
    for bar in rows:
        by_day.setdefault(bar.timestamp.astimezone(TZ).date(), []).append(bar)
    prior_days = sorted(day for day in by_day if day < current_day)
    amount_days = prior_days[-5:]
    traded = [
        sum(float(bar.close) * float(bar.volume) for bar in by_day[day])
        for day in amount_days
    ]
    amount5 = float(median(traded)) if traded else None

    fifteen = aggregate_completed_15m_from_5m(rows, as_of=as_of)
    closes = [float(bar.close) for bar in fifteen]
    above: list[float | None] = []
    for i, bar in enumerate(fifteen):
        if i < 19:
            above.append(None)
        else:
            ma20 = sum(closes[i - 19:i + 1]) / 20.0
            above.append(1.0 if float(bar.close) >= ma20 else 0.0)
    rolling: list[float | None] = []
    for i in range(len(above)):
        window = [value for value in above[max(0, i - 15):i + 1] if value is not None]
        rolling.append(sum(window) / len(window) if len(window) >= 8 else None)
    prior_two = set(prior_days[-2:])
    prior_ratio = [
        rolling[i] for i, bar in enumerate(fifteen)
        if bar.timestamp.astimezone(TZ).date() in prior_two
    ]
    above_ratio = float(prior_ratio[-1]) if prior_ratio and prior_ratio[-1] is not None else None
    history_days = float(len(prior_days))

    latest5 = rows[-1]
    if as_of - latest5.timestamp > timedelta(minutes=8):
        raise NativePriceFeatureError("selection_latest_5m_bar_stale")
    latest15 = fifteen[-1] if fifteen else latest5
    values = {
        "sel_amount5": amount5,
        "sel_above_ratio": above_ratio,
        "sel_hist_days": history_days,
    }
    validity = {key: value is not None and math.isfinite(float(value)) for key, value in values.items()}
    stamp5 = latest5.timestamp.astimezone(timezone.utc).isoformat()
    stamp15 = latest15.timestamp.astimezone(timezone.utc).isoformat()
    return {
        **values,
        "__meta__": {
            "source": source, "source_revision": source_revision,
            "price_basis": price_basis, "asset_type": "bond", "timeframe": "5m",
            "bar_timestamp": stamp5, "as_of": as_of.astimezone(timezone.utc).isoformat(),
            "closed_bar": True, "fresh": True,
            "validity": "valid" if all(validity.values()) else "partial",
            "warmup_complete": True, "feature_validity": validity,
            "feature_fresh": {key: True for key in values},
            "feature_warmup_complete": dict(validity),
            "feature_provenance": {
                "sel_amount5": {
                    "asset_type": "bond", "timeframe": "1d", "bar_timestamp": stamp5,
                    "source": source, "source_revision": source_revision,
                    "price_basis": price_basis,
                    "dependency": "median of prior five session sums(close*volume)",
                },
                "sel_above_ratio": {
                    "asset_type": "bond", "timeframe": "15m", "bar_timestamp": stamp15,
                    "source": source, "source_revision": source_revision,
                    "price_basis": price_basis,
                    "dependency": "last valid V1 above_ratio over previous two sessions; 20-bar MA and 16-bar rolling mean",
                },
                "sel_hist_days": {
                    "asset_type": "bond", "timeframe": "1d", "bar_timestamp": stamp5,
                    "source": source, "source_revision": source_revision,
                    "price_basis": price_basis,
                    "dependency": "count of distinct completed prior sessions",
                },
            },
        },
    }
