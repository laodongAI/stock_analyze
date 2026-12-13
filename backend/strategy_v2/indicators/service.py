"""Deterministic pure-Python indicator calculations.

Formula compatibility target: stock_analysis.indicators on main.
No market-data I/O, wall-clock reads, mutable global cache or future-bar access.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import math
from typing import Callable

from .contracts import Bar, IndicatorRequest, IndicatorSnapshot, IndicatorValue

IMPLEMENTATION_VERSION = "v2-indicators-1"


@dataclass(frozen=True, slots=True)
class IndicatorSpec:
    key: str
    formula: str
    parameters: tuple[tuple[str, int | float], ...]
    warmup_bars: int
    unit: str


def _finite(value: float) -> bool:
    return math.isfinite(value)


def _ema(values: tuple[float, ...], span: int) -> tuple[float, ...]:
    if span < 1:
        raise ValueError("EMA span must be >= 1")
    if not values:
        return ()
    alpha = 2.0 / (span + 1.0)
    out = [values[0]]
    for value in values[1:]:
        out.append(out[-1] + alpha * (value - out[-1]))
    return tuple(out)


def _rolling_extreme(values: tuple[float, ...], period: int, fn: Callable) -> tuple[float, ...]:
    if period < 1:
        raise ValueError("period must be >= 1")
    return tuple(fn(values[max(0, i - period + 1):i + 1]) for i in range(len(values)))


def _rsi(closes: tuple[float, ...], period: int) -> tuple[float, ...]:
    if period < 1:
        raise ValueError("RSI period must be >= 1")
    if not closes:
        return ()
    gains = [math.nan]
    losses = [math.nan]
    for previous, current in zip(closes, closes[1:]):
        delta = current - previous
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))
    avg_gain = avg_loss = math.nan
    out = [50.0]
    alpha = 1.0 / period
    for i in range(1, len(closes)):
        gain, loss = gains[i], losses[i]
        if i == 1:
            avg_gain, avg_loss = gain, loss
        else:
            avg_gain += alpha * (gain - avg_gain)
            avg_loss += alpha * (loss - avg_loss)
        if avg_loss == 0:
            out.append(50.0)
        else:
            rs = avg_gain / avg_loss
            out.append(100.0 - 100.0 / (1.0 + rs))
    return tuple(out)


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
    def specs(self) -> tuple[IndicatorSpec, ...]:
        return (
            IndicatorSpec("macd_dif", "EMA(close,fast)-EMA(close,slow)", (("fast", self.macd_fast), ("slow", self.macd_slow)), self.macd_slow, "price"),
            IndicatorSpec("macd_dea", "EMA(macd_dif,signal)", (("signal", self.macd_signal),), self.macd_slow + self.macd_signal, "price"),
            IndicatorSpec("macd_hist", "2*(DIF-DEA)", (), self.macd_slow + self.macd_signal, "price"),
            IndicatorSpec("kdj_j", "3*K-2*D; RSV rolling high/low; K/D EMA(alpha=1/3)", (("period", self.kdj_period),), self.kdj_period, "index"),
            IndicatorSpec("rsi", "Wilder EWM RSI; zero-loss fallback=50 (V1 compatible)", (("period", self.rsi_period),), self.rsi_period + 1, "index"),
            IndicatorSpec("atr", "SMA(TR,period), min_periods=1 (V1 compatible)", (("period", self.atr_period),), self.atr_period, "price"),
            IndicatorSpec("volume_ratio", "volume / SMA(volume,period)", (("period", self.volume_period),), self.volume_period, "ratio"),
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
        fast = _ema(closes, self.macd_fast)
        slow = _ema(closes, self.macd_slow)
        dif = tuple(a - b for a, b in zip(fast, slow))
        dea = _ema(dif, self.macd_signal)
        hist = tuple(2.0 * (a - b) for a, b in zip(dif, dea))

        rsv = []
        for i, close in enumerate(closes):
            low_n = min(lows[max(0, i - self.kdj_period + 1):i + 1])
            high_n = max(highs[max(0, i - self.kdj_period + 1):i + 1])
            rsv.append((close - low_n) / (high_n - low_n) * 100.0 if high_n != low_n else 50.0)
        # V1 K/D smoothing uses EMA(alpha=1/3), equivalent to span=5.
        k_values = _ema(tuple(rsv), 5)
        d_values = _ema(k_values, 5)
        j_values = tuple(3.0 * k - 2.0 * d for k, d in zip(k_values, d_values))
        rsi_values = _rsi(closes, self.rsi_period)

        tr = []
        for i, bar in enumerate(bars):
            if i == 0:
                tr.append(bar.high - bar.low)
            else:
                prev = closes[i - 1]
                tr.append(max(bar.high - bar.low, abs(bar.high - prev), abs(bar.low - prev)))
        atr_values = tuple(sum(tr[max(0, i - self.atr_period + 1):i + 1]) /
                            len(tr[max(0, i - self.atr_period + 1):i + 1]) for i in range(len(tr)))
        volume_mean = tuple(sum(volumes[max(0, i - self.volume_period + 1):i + 1]) /
                             len(volumes[max(0, i - self.volume_period + 1):i + 1]) for i in range(len(volumes)))
        volume_ratio = tuple((v / m if m > 0 else math.nan) for v, m in zip(volumes, volume_mean))
        change_pct = tuple(math.nan if i == 0 or closes[i - 1] == 0 else closes[i] / closes[i - 1] - 1.0
                           for i in range(len(closes)))
        def sma(series: tuple[float, ...], period: int) -> tuple[float, ...]:
            return tuple(sum(series[max(0, i - period + 1):i + 1]) /
                         len(series[max(0, i - period + 1):i + 1]) for i in range(len(series)))
        ma5, ma10, ma20 = sma(closes, 5), sma(closes, 10), sma(closes, 20)
        ema12, ema26 = _ema(closes, 12), _ema(closes, 26)

        latest = len(bars) - 1
        warmup = max(self.macd_slow + self.macd_signal, self.kdj_period,
                     self.rsi_period + 1, self.atr_period, self.volume_period, 2)
        valid = latest + 1 >= warmup
        series_map: dict[str, tuple[tuple[float, ...], str]] = {
            "macd_dif": (dif, "price"), "macd_dea": (dea, "price"),
            "macd_hist": (hist, "price"), "kdj_k": (k_values, "index"),
            "kdj_d": (d_values, "index"), "kdj_j": (j_values, "index"),
            "rsi": (rsi_values, "index"), "atr": (atr_values, "price"),
            "volume_sma": (volume_mean, "volume"), "volume_ratio": (volume_ratio, "ratio"),
            "change_pct": (change_pct, "ratio"), "ma5": (ma5, "price"),
            "ma10": (ma10, "price"), "ma20": (ma20, "price"),
            "ema12": (ema12, "price"), "ema26": (ema26, "price"),
        }

        if stock_bars is not None:
            stock_bars = tuple(stock_bars)
            if any(not isinstance(b.timestamp, datetime) or b.timestamp.tzinfo is None or b.timestamp > request.as_of for b in stock_bars):
                raise ValueError("stock bars must have timezone-aware timestamps not later than as_of")
            if any(stock_bars[i].timestamp >= stock_bars[i + 1].timestamp for i in range(len(stock_bars) - 1)):
                raise ValueError("stock bars must be strictly time ordered without duplicates")
            for stock_bar in stock_bars:
                stock_values = (stock_bar.open, stock_bar.high, stock_bar.low, stock_bar.close, stock_bar.volume)
                if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and _finite(float(v)) for v in stock_values):
                    raise ValueError("stock OHLCV values must be finite numbers")
            stock_by_time = {b.timestamp: b for b in stock_bars if b.is_closed}
            aligned = [(b, stock_by_time.get(b.timestamp)) for b in bars]
            relative_values = [math.nan] * len(bars)
            matched: list[tuple[int, Bar, Bar]] = [
                (i, bond, stock) for i, (bond, stock) in enumerate(aligned) if stock is not None
            ]
            for pos in range(self.relative_period, len(matched)):
                index, bond_end, stock_end = matched[pos]
                _, bond_start, stock_start = matched[pos - self.relative_period]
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
        latest = len(bars) - 1
        warmup = max(self.macd_slow + self.macd_signal, self.kdj_period,
                     self.rsi_period + 1, self.atr_period, self.volume_period, 2)
        valid = latest + 1 >= warmup
        def put(key: str, series: tuple[float, ...], unit: str) -> None:
            value = series[-1]
            values[key] = IndicatorValue(value if _finite(value) else None, unit,
                                         _finite(value), None if _finite(value) else "INSUFFICIENT_OR_ZERO_DENOMINATOR")
        for key, series, unit in (
            ("macd_dif", dif, "price"), ("macd_dea", dea, "price"), ("macd_hist", hist, "price"),
            ("kdj_k", k_values, "index"), ("kdj_d", d_values, "index"), ("kdj_j", j_values, "index"),
            ("rsi", rsi_values, "index"), ("atr", atr_values, "price"),
            ("volume_sma", volume_mean, "volume"), ("volume_ratio", volume_ratio, "ratio"),
            ("change_pct", change_pct, "ratio"), ("ma5", ma5, "price"),
            ("ma10", ma10, "price"), ("ma20", ma20, "price"),
            ("ema12", ema12, "price"), ("ema26", ema26, "price"),
        ):
            put(key, series, unit)

        if stock_bars is not None:
            stock_bars = tuple(stock_bars)
            if any(not isinstance(b.timestamp, datetime) or b.timestamp.tzinfo is None or b.timestamp > request.as_of for b in stock_bars):
                raise ValueError("stock bars must have timezone-aware timestamps not later than as_of")
            if any(stock_bars[i].timestamp >= stock_bars[i + 1].timestamp for i in range(len(stock_bars) - 1)):
                raise ValueError("stock bars must be strictly time ordered without duplicates")
            for stock_bar in stock_bars:
                stock_values = (stock_bar.open, stock_bar.high, stock_bar.low, stock_bar.close, stock_bar.volume)
                if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and _finite(float(v)) for v in stock_values):
                    raise ValueError("stock OHLCV values must be finite numbers")
            stock_by_time = {b.timestamp: b for b in stock_bars if b.is_closed}
            aligned = [(b, stock_by_time.get(b.timestamp)) for b in bars]
            valid_pairs = [(b, s) for b, s in aligned if s is not None]
            relative = None
            if len(valid_pairs) > self.relative_period:
                bond_start, bond_end = valid_pairs[-self.relative_period-1][0].close, valid_pairs[-1][0].close
                stock_start, stock_end = valid_pairs[-self.relative_period-1][1].close, valid_pairs[-1][1].close
                if bond_start > 0 and stock_start > 0:
                    relative = (bond_end / bond_start - 1.0) - (stock_end / stock_start - 1.0)
            values["stock_bond_relative_strength"] = IndicatorValue(
                relative, "ratio", relative is not None and _finite(relative),
                None if relative is not None and _finite(relative) else "INSUFFICIENT_ALIGNED_STOCK_BARS")

