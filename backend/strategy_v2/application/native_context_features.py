"""Point-in-time stock/index context features required by V1 intraday rules."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
from typing import Mapping, Sequence

from backend.strategy_v2.indicators import Bar
from .native_price_features import (
    NativePriceFeatureError,
    _validate_bars,
    aggregate_completed_15m_from_5m,
    _v1_volume_ratios,
)


def _macd(close: Sequence[float]) -> tuple[tuple[float, ...], tuple[float, ...], tuple[float, ...]]:
    """Match stock_analysis.indicators.macd: adjust=False, spans 12/26/9, hist=2*(DIF-DEA)."""
    if len(close) < 35:
        raise NativePriceFeatureError("context_macd_warmup_incomplete")
    fast_alpha, slow_alpha, signal_alpha = 2 / 13, 2 / 27, 2 / 10
    fast: list[float] = []
    slow: list[float] = []
    dif: list[float] = []
    dea: list[float] = []
    hist: list[float] = []
    for value in close:
        fast.append(value if not fast else fast[-1] + fast_alpha * (value - fast[-1]))
        slow.append(value if not slow else slow[-1] + slow_alpha * (value - slow[-1]))
        d = fast[-1] - slow[-1]
        dif.append(d)
        dea.append(d if not dea else dea[-1] + signal_alpha * (d - dea[-1]))
        hist.append(2.0 * (d - dea[-1]))
    return tuple(dif), tuple(dea), tuple(hist)


def _validate_context(
    bars: Sequence[Bar], *, as_of: datetime, source: str, source_revision: str,
    price_basis: str, asset_type: str, timeframe: str,
) -> tuple[Bar, ...]:
    if not all(isinstance(value, str) and value.strip() for value in (
        source, source_revision, price_basis,
    )):
        raise NativePriceFeatureError("context_feature_provenance_missing")
    rows = _validate_bars(bars, as_of=as_of, timeframe=timeframe)
    if len(rows) < 4:
        raise NativePriceFeatureError(f"{asset_type}_{timeframe}_history_incomplete")
    return rows


def derive_stock_context_features(
    *, stock_5m_bars: Sequence[Bar], as_of: datetime,
    source: str, source_revision: str, price_basis: str,
    max_age_minutes: int = 8,
) -> dict:
    """V1 stock-up/three-bar return plus stock 15m MACD histogram."""
    rows = _validate_context(
        stock_5m_bars, as_of=as_of, source=source, source_revision=source_revision,
        price_basis=price_basis, asset_type="stock", timeframe="5m",
    )
    if as_of - rows[-1].timestamp > timedelta(minutes=max_age_minutes):
        raise NativePriceFeatureError("stock_5m_latest_bar_stale")
    if rows[-4].close <= 0:
        raise NativePriceFeatureError("stock_return_denominator_invalid")
    ret3 = float(rows[-1].close / rows[-4].close - 1.0)
    _, _, hist5 = _macd(tuple(float(bar.close) for bar in rows))
    stock15 = aggregate_completed_15m_from_5m(rows, as_of=as_of)
    if len(stock15) < 35:
        raise NativePriceFeatureError("stock_15m_macd_warmup_incomplete")
    _, _, hist = _macd(tuple(float(bar.close) for bar in stock15))
    values = {"stk_ret3": ret3, "stk_hist5": float(hist5[-1]),
              "stk_bar_up": float(rows[-1].close > rows[-1].open),
              "stk_close": float(rows[-1].close), "stk_hist15": float(hist[-1])}
    if not all(math.isfinite(value) for value in values.values()):
        raise NativePriceFeatureError("stock_context_non_finite")
    return {
        **values,
        "__meta__": _metadata(
            values, rows[-1], as_of, source, source_revision, price_basis,
            asset_type="stock", timeframe="5m",
            dependencies={"stk_ret3": "stock 5m close[-1]/close[-4]-1",
                          "stk_hist5": "stock 5m MACD(12,26,9) histogram",
                          "stk_bar_up": "latest completed stock 5m close > open",
                          "stk_close": "latest completed stock 5m close",
                          "stk_hist15": "stock 5m aggregated to completed 15m; MACD(12,26,9)"},
            feature_timeframes={"stk_ret3": "5m", "stk_hist5": "5m", "stk_bar_up": "5m",
                                "stk_close": "5m", "stk_hist15": "15m"},
            feature_timestamps={"stk_ret3": rows[-1].timestamp, "stk_hist5": rows[-1].timestamp,
                                "stk_bar_up": rows[-1].timestamp, "stk_close": rows[-1].timestamp,
                                "stk_hist15": stock15[-1].timestamp},
        ),
    }


def derive_index_context_features(
    *, index_5m_bars: Sequence[Bar], as_of: datetime,
    source: str, source_revision: str, price_basis: str,
    volume_trusted: bool, red_volume_threshold: float = 1.15,
    max_age_minutes: int = 8,
) -> dict:
    """V1 index 15m MACD regime, prior-only volume ratio and red-zone entry event."""
    if not isinstance(volume_trusted, bool):
        raise NativePriceFeatureError("volume_trusted_must_be_boolean")
    if not math.isfinite(red_volume_threshold) or red_volume_threshold <= 0:
        raise NativePriceFeatureError("red_volume_threshold_invalid")
    rows = _validate_context(
        index_5m_bars, as_of=as_of, source=source, source_revision=source_revision,
        price_basis=price_basis, asset_type="index", timeframe="5m",
    )
    from datetime import timedelta
    if as_of - rows[-1].timestamp > timedelta(minutes=max_age_minutes):
        raise NativePriceFeatureError("index_5m_latest_bar_stale")
    fifteen = aggregate_completed_15m_from_5m(rows, as_of=as_of)
    if len(fifteen) < 35:
        raise NativePriceFeatureError("index_15m_macd_warmup_incomplete")
    _, _, hist5 = _macd(tuple(float(bar.close) for bar in rows))
    dif, dea, hist = _macd(tuple(float(bar.close) for bar in fifteen))
    ratios = _v1_volume_ratios(fifteen, trusted=volume_trusted)
    current_ratio = ratios[-1]
    regime = "red" if hist[-1] > 0 else "green" if hist[-1] < 0 else "neutral"
    entered_red = None if current_ratio is None else bool(
        hist[-2] <= 0 < hist[-1]
        and current_ratio >= red_volume_threshold
    )
    values = {
        "idx_close": float(rows[-1].close),
        "idx_prev_close5": float(rows[-2].close),
        "idx_hist5": float(hist5[-1]),
        "idx_hist5_prev": float(hist5[-2]),
        "idx_available": 1.0,
        "idx_regime15": regime,
        "idx_hist15": float(hist[-1]),
        "idx_hist15_prev": float(hist[-2]),
        "idx_vr15": current_ratio,
        "idx_enter_red_vol": entered_red,
    }
    return {
        **values,
        "__meta__": _metadata(
            values, rows[-1], as_of, source, source_revision, price_basis,
            asset_type="index", timeframe="5m",
            dependencies={
                "idx_close": "latest completed index 5m close",
                "idx_prev_close5": "previous completed index 5m close",
                "idx_hist5": "index 5m MACD(12,26,9) histogram",
                "idx_hist5_prev": "previous completed index 5m MACD histogram",
                "idx_available": "V1 index _index_frame idx_bar_no >= 35 completed 15m bars",
                "idx_regime15": "index 5m aggregated to completed 15m; MACD histogram sign",
                "idx_hist15": "MACD(12,26,9), hist=2*(DIF-DEA)",
                "idx_hist15_prev": "previous completed 15m MACD histogram",
                "idx_vr15": "prior same-clock-slot median volume ratio; unavailable unless trusted",
                "idx_enter_red_vol": "hist crosses <=0 to >0 and trusted volume ratio meets threshold",
            },
            feature_timeframes={key: ("5m" if key in {"idx_close", "idx_prev_close5", "idx_hist5", "idx_hist5_prev"} else "15m") for key in values},
            feature_timestamps={key: (rows[-1].timestamp if key in {"idx_close", "idx_prev_close5", "idx_hist5", "idx_hist5_prev"} else fifteen[-1].timestamp) for key in values},
        ),
    }


def _metadata(values, latest, as_of, source, source_revision, price_basis, *,
              asset_type: str, timeframe: str, dependencies: dict,
              feature_timeframes: Mapping[str, str] | None = None,
              feature_timestamps: Mapping[str, datetime] | None = None) -> dict:
    validity = {
        key: value is not None and (
            not isinstance(value, float) or math.isfinite(value)
        )
        for key, value in values.items()
    }
    stamp = latest.timestamp.astimezone(timezone.utc).isoformat()
    feature_timeframes = dict(feature_timeframes or {})
    feature_timestamps = dict(feature_timestamps or {})
    return {
        "source": source, "source_revision": source_revision,
        "price_basis": price_basis, "asset_type": asset_type,
        "timeframe": timeframe, "bar_timestamp": stamp,
        "as_of": as_of.astimezone(timezone.utc).isoformat(),
        "closed_bar": True, "fresh": True,
        "validity": "valid" if all(validity.values()) else "partial",
        "warmup_complete": True, "feature_validity": validity,
        "feature_fresh": {key: True for key in values},
        "feature_warmup_complete": {key: validity[key] for key in values},
        "feature_provenance": {
            key: {"asset_type": asset_type, "timeframe": feature_timeframes.get(key, timeframe),
                  "bar_timestamp": feature_timestamps.get(key, latest.timestamp).astimezone(timezone.utc).isoformat(), "source": source,
                  "source_revision": source_revision, "price_basis": price_basis,
                  "dependency": dependencies[key]}
            for key in values
        },
    }
