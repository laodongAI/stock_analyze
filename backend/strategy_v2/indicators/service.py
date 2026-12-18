"""Deterministic indicator snapshot orchestration over shared market formulas.

No market-data I/O, wall-clock reads, mutable global cache or future-bar access.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import math
from domains.market.indicator_math import (
    atr_values,
    ema_values,
    kdj_values,
    macd_values,
    rsi_values,
    sma_values,
)

from .contracts import Bar, IndicatorRequest, IndicatorSnapshot, IndicatorValue
from .feature_specs import FeatureSpec, build_indicator_feature_specs

IMPLEMENTATION_VERSION = "v2-indicators-2"


@dataclass(frozen=True, slots=True)
class IndicatorSpec:
    key: str
    formula: str
    parameters: tuple[tuple[str, int | float], ...]
    warmup_bars: int
    unit: str


def _finite(value: float) -> bool:
    return math.isfinite(value)


class IndicatorService:
    """Calculate a fixed, versioned indicator set from completed OHLCV bars."""

    def __init__(self, *, macd_fast: int = 12, macd_slow: int = 26,
                 macd_signal: int = 9, kdj_period: int = 9,
                 rsi_period: int = 14, atr_period: int = 14,
                 volume_period: int = 20, relative_period: int = 1) -> None:
        if min(macd_fast, macd_slow, macd_signal, kdj_period, rsi_period,
               atr_period, volume_period, relative_period) < 1:
            raise ValueError("indicator periods must be positive")
        if macd_fast >= macd_slow:
            raise ValueError("MACD fast period must be less than slow period")
        self.macd_fast, self.macd_slow, self.macd_signal = macd_fast, macd_slow, macd_signal
        self.kdj_period, self.rsi_period, self.atr_period = kdj_period, rsi_period, atr_period
        self.volume_period, self.relative_period = volume_period, relative_period

    @property
    def feature_specs(self) -> tuple[FeatureSpec, ...]:
        """Full semantic contracts matching this service instance and its parameters."""
        return build_indicator_feature_specs(
            macd_fast=self.macd_fast, macd_slow=self.macd_slow,
            macd_signal=self.macd_signal, kdj_period=self.kdj_period,
            rsi_period=self.rsi_period, atr_period=self.atr_period,
            volume_period=self.volume_period, relative_period=self.relative_period,
        )

    @property
    def specs(self) -> tuple[IndicatorSpec, ...]:
        return (
            IndicatorSpec(
                "macd_dif", "EMA(close,fast)-EMA(close,slow)",
                (("fast", self.macd_fast), ("slow", self.macd_slow)),
                self.macd_slow + self.macd_signal, "price",
            ),
            IndicatorSpec(
                "macd_dea", "EMA(macd_dif,signal)",
                (("signal", self.macd_signal),),
                self.macd_slow + self.macd_signal, "price",
            ),
            IndicatorSpec(
                "macd_hist", "2*(DIF-DEA)", (),
                self.macd_slow + self.macd_signal, "price",
            ),
            IndicatorSpec(
                "kdj_j", "3*K-2*D; RSV rolling high/low; K/D EMA(span=5, adjust=False); RSV period controls rolling high/low",
                (("period", self.kdj_period),), self.kdj_period, "index",
            ),
            IndicatorSpec(
                "rsi", "Wilder EWM RSI; zero-loss fallback=50 (V1 compatible)",
                (("period", self.rsi_period),), self.rsi_period + 1, "index",
            ),
            IndicatorSpec(
                "atr", "SMA(TR,period), min_periods=1 (V1 compatible)",
                (("period", self.atr_period),), self.atr_period, "price",
            ),
            IndicatorSpec(
                "volume_ratio", "volume / SMA(volume,period)",
                (("period", self.volume_period),), self.volume_period, "ratio",
            ),
            IndicatorSpec("change_pct", "close / previous_close - 1", (), 2, "ratio"),
            IndicatorSpec("ma5", "SMA(close,5)", (("period", 5),), 5, "price"),
            IndicatorSpec("ma10", "SMA(close,10)", (("period", 10),), 10, "price"),
            IndicatorSpec("ma20", "SMA(close,20)", (("period", 20),), 20, "price"),
            IndicatorSpec("ema12", "EMA(close,12)", (("period", 12),), 12, "price"),
            IndicatorSpec("ema26", "EMA(close,26)", (("period", 26),), 26, "price"),
        )

    def calculate(self, request: IndicatorRequest, *, stock_bars: tuple[Bar, ...] | None = None) -> IndicatorSnapshot:
        if not request.symbol or not request.market or not request.timeframe:
            raise ValueError("symbol, market and timeframe are required")
        if not request.source or not request.source_revision or not request.price_basis:
            raise ValueError("source, source_revision and price_basis are required")
        if not isinstance(request.as_of, datetime) or request.as_of.tzinfo is None:
            raise ValueError("as_of must be a timezone-aware datetime")
        bars = tuple(request.bars)
        if any(not isinstance(b.timestamp, datetime) or b.timestamp.tzinfo is None for b in bars):
            raise ValueError("bar timestamps must be timezone-aware datetimes")
        if any(b.timestamp > request.as_of for b in bars):
            raise ValueError("future bar exceeds as_of")
        if any(bars[i].timestamp >= bars[i + 1].timestamp for i in range(len(bars) - 1)):
            raise ValueError("bars must be strictly time ordered without duplicates")
        for bar in bars:
            values = (bar.open, bar.high, bar.low, bar.close, bar.volume)
            if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and _finite(float(v)) for v in values):
                raise ValueError("OHLCV values must be finite numbers")
            if any(value <= 0 for value in (bar.open, bar.high, bar.low, bar.close)):
                raise ValueError("OHLC prices must be positive")
            if bar.high < max(bar.open, bar.close, bar.low) or bar.low > min(bar.open, bar.close, bar.high):
                raise ValueError("invalid OHLC range")
            if bar.volume < 0:
                raise ValueError("volume cannot be negative")
        if request.include_unclosed_tail:
            bars = tuple(b for b in bars if b.is_closed)
        elif any(not b.is_closed for b in bars):
            raise ValueError("unclosed bars are not accepted by default")
        if any(b.timestamp > request.as_of for b in bars):
            raise ValueError("future bar exceeds as_of after filtering")
        if not bars:
            return IndicatorSnapshot(request.symbol, request.market, request.timeframe,
                request.as_of, None, request.source, request.source_revision, request.price_basis,
                "missing", False, 0, {}, IMPLEMENTATION_VERSION)

        closes = tuple(float(b.close) for b in bars)
        highs = tuple(float(b.high) for b in bars)
        lows = tuple(float(b.low) for b in bars)
        volumes = tuple(float(b.volume) for b in bars)
        def as_float_series(values):
            return tuple(math.nan if value is None else float(value) for value in values)

        dif, dea, hist = (
            as_float_series(values)
            for values in macd_values(
                closes, self.macd_fast, self.macd_slow, self.macd_signal
            )
        )
        k_values, d_values, j_values = (
            as_float_series(values)
            for values in kdj_values(highs, lows, closes, self.kdj_period)
        )
        rsi_series = as_float_series(rsi_values(closes, self.rsi_period))
        atr_series = as_float_series(
            atr_values(highs, lows, closes, self.atr_period)
        )
        volume_mean = tuple(
            value if value is not None else math.nan
            for value in sma_values(volumes, self.volume_period)
        )
        volume_meta = dict(request.volume_metadata)
        expected_volume_period = request.timeframe.removesuffix("m")
        volume_trusted = (
            volume_meta.get("source") in {"eastmoney_push2his", "akshare_eastmoney_cov_min", "sina_kline"}
            and volume_meta.get("unit") == "手"
            and volume_meta.get("mode") == "per_bar"
            and str(volume_meta.get("period") or "") == expected_volume_period
        )
        volume_sma = volume_mean if volume_trusted else tuple(math.nan for _ in volume_mean)
        volume_ratio = (
            tuple((v / m if m > 0 else math.nan) for v, m in zip(volumes, volume_mean))
            if volume_trusted else tuple(math.nan for _ in volume_mean)
        )
        change_pct = tuple(math.nan if i == 0 or closes[i - 1] == 0 else closes[i] / closes[i - 1] - 1.0
                           for i in range(len(closes)))
        ma5, ma10, ma20 = (
            as_float_series(sma_values(closes, period))
            for period in (5, 10, 20)
        )
        ema12 = as_float_series(ema_values(closes, 12))
        ema26 = as_float_series(ema_values(closes, 26))

        latest = len(bars) - 1
        warmup = max(self.macd_slow + self.macd_signal, self.kdj_period,
                     self.rsi_period + 1, self.atr_period, 20, 2)
        if volume_trusted:
            warmup = max(warmup, self.volume_period)
        if stock_bars is not None:
            warmup = max(warmup, self.relative_period + 1)
        valid = latest + 1 >= warmup
        series_map: dict[str, tuple[tuple[float, ...], str]] = {
            "macd_dif": (dif, "price"), "macd_dea": (dea, "price"),
            "macd_hist": (hist, "price"), "kdj_k": (k_values, "index"),
            "kdj_d": (d_values, "index"), "kdj_j": (j_values, "index"),
            "rsi": (rsi_series, "index"), "atr": (atr_series, "price"),
            "volume_sma": (volume_sma, "volume"), "volume_ratio": (volume_ratio, "ratio"),
            "change_pct": (change_pct, "ratio"), "ma5": (ma5, "price"),
            "ma10": (ma10, "price"), "ma20": (ma20, "price"),
            "ema12": (ema12, "price"), "ema26": (ema26, "price"),
        }

        if stock_bars is not None:
            stock_bars = tuple(stock_bars)
            if any(
                not isinstance(b.timestamp, datetime)
                or b.timestamp.tzinfo is None
                or b.timestamp > request.as_of
                for b in stock_bars
            ):
                raise ValueError("stock bars must have timezone-aware timestamps not later than as_of")
            if any(stock_bars[i].timestamp >= stock_bars[i + 1].timestamp for i in range(len(stock_bars) - 1)):
                raise ValueError("stock bars must be strictly time ordered without duplicates")
            for stock_bar in stock_bars:
                stock_values = (stock_bar.open, stock_bar.high, stock_bar.low, stock_bar.close, stock_bar.volume)
                if not all(
                    isinstance(v, (int, float))
                    and not isinstance(v, bool)
                    and _finite(float(v))
                    for v in stock_values
                ):
                    raise ValueError("stock OHLCV values must be finite numbers")
                if any(value <= 0 for value in (
                    stock_bar.open, stock_bar.high, stock_bar.low, stock_bar.close
                )):
                    raise ValueError("stock OHLC prices must be positive")
                if (
                    stock_bar.high < max(stock_bar.open, stock_bar.close, stock_bar.low)
                    or stock_bar.low > min(stock_bar.open, stock_bar.close, stock_bar.high)
                ):
                    raise ValueError("invalid stock OHLC range")
                if stock_bar.volume < 0:
                    raise ValueError("stock volume cannot be negative")
            stock_by_time = {b.timestamp: b for b in stock_bars if b.is_closed}
            aligned = [(b, stock_by_time.get(b.timestamp)) for b in bars]
            relative_values = [math.nan] * len(bars)
            matched: list[tuple[int, Bar, Bar]] = [
                (i, bond, stock) for i, (bond, stock) in enumerate(aligned) if stock is not None
            ]
            for pos in range(self.relative_period, len(matched)):
                index, bond_end, stock_end = matched[pos]
                start_index, bond_start, stock_start = matched[pos - self.relative_period]
                # A relative-period comparison is defined in bond-bar intervals,
                # not merely in the count of surviving stock matches. If an
                # intermediate stock Bar is absent, do not stretch the return
                # window silently; leave this feature invalid for that endpoint.
                if index - start_index != self.relative_period:
                    continue
                if bond_start.close > 0 and stock_start.close > 0:
                    relative_values[index] = (
                        (bond_end.close / bond_start.close - 1.0)
                        - (stock_end.close / stock_start.close - 1.0)
                    )
            series_map["stock_bond_relative_strength"] = (tuple(relative_values), "ratio")

        from types import MappingProxyType
        history = {
            key: tuple(
                IndicatorValue(value if _finite(value) else None, unit, _finite(value),
                               None if _finite(value) else "INSUFFICIENT_OR_ZERO_DENOMINATOR")
                for value in series
            )
            for key, (series, unit) in series_map.items()
        }
        values = {key: items[-1] for key, items in history.items()}
        return IndicatorSnapshot(request.symbol, request.market, request.timeframe,
            request.as_of, bars[-1].timestamp, request.source, request.source_revision,
            request.price_basis, "valid" if valid else "warmup", valid, len(bars),
            MappingProxyType(values), IMPLEMENTATION_VERSION, MappingProxyType(history))
