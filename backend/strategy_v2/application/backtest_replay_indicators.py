"""Deterministic chart indicators derived only from persisted run bars."""
from __future__ import annotations

from typing import Any


def replay_ema(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    alpha = 2.0 / (period + 1.0)
    output = [values[0]]
    for value in values[1:]:
        output.append(alpha * value + (1.0 - alpha) * output[-1])
    return output


def replay_indicators(
    highs: list[float], lows: list[float], closes: list[float],
) -> dict[str, list[float | None]]:
    """Calculate indicators from an aligned, chronological OHLC close-bar sequence."""
    if not (len(highs) == len(lows) == len(closes)):
        raise ValueError("highs/lows/closes 长度必须一致")
    if any(high < low for high, low in zip(highs, lows)):
        raise ValueError("high 不得小于 low")

    def moving_average(period: int) -> list[float | None]:
        return [
            None if index + 1 < period else sum(closes[index + 1 - period:index + 1]) / period
            for index in range(len(closes))
        ]

    ema12, ema26 = replay_ema(closes, 12), replay_ema(closes, 26)
    dif = [left - right for left, right in zip(ema12, ema26)]
    dea = replay_ema(dif, 9)
    hist = [(left - right) * 2.0 for left, right in zip(dif, dea)]
    k_values: list[float] = []
    d_values: list[float] = []
    k, d = 50.0, 50.0
    for index, close in enumerate(closes):
        start = max(0, index - 8)
        highest, lowest = max(highs[start:index + 1]), min(lows[start:index + 1])
        rsv = 50.0 if highest == lowest else (close - lowest) / (highest - lowest) * 100.0
        k = (2.0 * k + rsv) / 3.0
        d = (2.0 * d + k) / 3.0
        k_values.append(k)
        d_values.append(d)
    gains = [0.0]
    losses = [0.0]
    for previous, current in zip(closes, closes[1:]):
        delta = current - previous
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))
    rsi: list[float | None] = []
    for index in range(len(closes)):
        start = max(1, index - 13)
        gain = sum(gains[start:index + 1])
        loss = sum(losses[start:index + 1])
        count = max(1, index - start + 1)
        avg_gain, avg_loss = gain / count, loss / count
        rsi.append(None if index < 14 else (
            100.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
        ))
    return {
        "ma5": moving_average(5), "ma10": moving_average(10), "ma20": moving_average(20),
        "dif": dif, "dea": dea, "hist": hist,
        "kdj_k": k_values, "kdj_d": d_values,
        "kdj_j": [3.0 * kv - 2.0 * dv for kv, dv in zip(k_values, d_values)],
        "rsi": rsi,
    }


__all__ = ["replay_ema", "replay_indicators"]
