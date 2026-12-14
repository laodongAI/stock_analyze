"""Pure sequence-based indicator formulas shared by V1 and Strategy V2.

This module has no pandas, database, transport or cache dependency. The pandas
facade in indicators.py and the native V2 IndicatorService both delegate here.
"""
from __future__ import annotations

import math
from typing import Sequence


Number = int | float


def _number(value: Number | None) -> float | None:
    if value is None:
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def ema_values(
    values: Sequence[Number | None],
    span: int,
    *,
    min_periods: int = 0,
) -> tuple[float | None, ...]:
    """Pandas-compatible adjust=False EMA, including ignore_na=False gaps."""
    if span < 1:
        raise ValueError("EMA span must be >= 1")
    if min_periods < 0:
        raise ValueError("EMA min_periods must be >= 0")
    if not values:
        return ()

    alpha = 2.0 / (span + 1.0)
    old_weight_factor = 1.0 - alpha
    weighted: float | None = None
    old_weight = 1.0
    valid_count = 0
    output: list[float | None] = []

    for raw in values:
        value = _number(raw)
        if weighted is not None:
            old_weight *= old_weight_factor
        if value is None:
            output.append(None)
            continue
        if weighted is None:
            weighted = value
        else:
            weighted = (
                old_weight * weighted + alpha * value
            ) / (old_weight + alpha)
        old_weight = 1.0
        valid_count += 1
        output.append(weighted if valid_count >= min_periods else None)
    return tuple(output)


def macd_values(
    closes: Sequence[Number | None],
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
    *,
    fast_min_periods: int = 0,
    slow_min_periods: int = 0,
    signal_min_periods: int = 0,
) -> tuple[tuple[float | None, ...], tuple[float | None, ...], tuple[float | None, ...]]:
    if fast < 1 or slow < 1 or signal < 1 or fast >= slow:
        raise ValueError("MACD periods must satisfy 1 <= fast < slow and signal >= 1")
    fast_line = ema_values(closes, fast, min_periods=fast_min_periods)
    slow_line = ema_values(closes, slow, min_periods=slow_min_periods)
    dif = tuple(
        left - right if left is not None and right is not None else None
        for left, right in zip(fast_line, slow_line, strict=True)
    )
    dea = ema_values(dif, signal, min_periods=signal_min_periods)
    hist = tuple(
        2.0 * (left - right) if left is not None and right is not None else None
        for left, right in zip(dif, dea, strict=True)
    )
    return dif, dea, hist


def rsi_values(
    closes: Sequence[Number | None], period: int = 14
) -> tuple[float | None, ...]:
    if period < 1:
        raise ValueError("RSI period must be >= 1")
    if not closes:
        return ()
    deltas: list[float | None] = [None]
    previous: float | None = None
    for raw in closes:
        current = _number(raw)
        if current is None or previous is None:
            deltas.append(None if previous is not None else None)
        else:
            deltas.append(current - previous)
        previous = current

    # The first delta slot corresponds to the first close; the loop above
    # produces one delta for each subsequent close.
    deltas = [None]
    normalized = [_number(value) for value in closes]
    for previous_close, current_close in zip(normalized, normalized[1:]):
        deltas.append(
            current_close - previous_close
            if previous_close is not None and current_close is not None
            else None
        )
    gains = tuple(max(value, 0.0) if value is not None else None for value in deltas)
    losses = tuple(max(-value, 0.0) if value is not None else None for value in deltas)
    span = 2 * period - 1
    avg_gain = ema_values(gains, span)
    avg_loss = ema_values(losses, span)
    output: list[float | None] = []
    for gain, loss in zip(avg_gain, avg_loss, strict=True):
        if gain is None or loss is None or loss == 0:
            output.append(50.0)
        else:
            relative_strength = gain / loss
            output.append(100.0 - 100.0 / (1.0 + relative_strength))
    return tuple(output)


def kdj_values(
    highs: Sequence[Number | None],
    lows: Sequence[Number | None],
    closes: Sequence[Number | None],
    period: int = 9,
) -> tuple[tuple[float | None, ...], tuple[float | None, ...], tuple[float | None, ...]]:
    if period < 1:
        raise ValueError("KDJ period must be >= 1")
    if not (len(highs) == len(lows) == len(closes)):
        raise ValueError("KDJ OHLC sequences must have equal lengths")

    rsv: list[float | None] = []
    for index, close in enumerate(closes):
        window_highs = [_number(value) for value in highs[max(0, index - period + 1):index + 1]]
        window_lows = [_number(value) for value in lows[max(0, index - period + 1):index + 1]]
        high_values = [value for value in window_highs if value is not None]
        low_values = [value for value in window_lows if value is not None]
        current = _number(close)
        if current is None or not high_values or not low_values:
            rsv.append(None)
            continue
        high_value, low_value = max(high_values), min(low_values)
        span = high_value - low_value
        rsv.append((current - low_value) / span * 100.0 if span else 50.0)

    k_values = ema_values(rsv, 5)
    d_values = ema_values(k_values, 5)
    j_values = tuple(
        3.0 * k - 2.0 * d if k is not None and d is not None else None
        for k, d in zip(k_values, d_values, strict=True)
    )
    return k_values, d_values, j_values


def sma_values(
    values: Sequence[Number | None], period: int
) -> tuple[float | None, ...]:
    if period < 1:
        raise ValueError("SMA period must be >= 1")
    output: list[float | None] = []
    window: list[float] = []
    for raw in values:
        value = _number(raw)
        window.append(value if value is not None else math.nan)
        window = window[-period:]
        valid = [item for item in window if math.isfinite(item)]
        output.append(sum(valid) / len(valid) if valid else None)
    return tuple(output)


def atr_values(
    highs: Sequence[Number | None],
    lows: Sequence[Number | None],
    closes: Sequence[Number | None],
    period: int = 14,
) -> tuple[float | None, ...]:
    if period < 1:
        raise ValueError("ATR period must be >= 1")
    if not (len(highs) == len(lows) == len(closes)):
        raise ValueError("ATR OHLC sequences must have equal lengths")
    true_ranges: list[float | None] = []
    previous_close: float | None = None
    for high_raw, low_raw, close_raw in zip(highs, lows, closes, strict=True):
        high, low, close = _number(high_raw), _number(low_raw), _number(close_raw)
        if high is None or low is None:
            true_ranges.append(None)
        elif previous_close is None:
            true_ranges.append(high - low)
        else:
            true_ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
        previous_close = close
    return sma_values(true_ranges, period)


__all__ = [
    "atr_values",
    "ema_values",
    "kdj_values",
    "macd_values",
    "rsi_values",
    "sma_values",
]
