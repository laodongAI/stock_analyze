"""Pandas facade over the shared pure market-indicator formulas."""
from __future__ import annotations

import pandas as pd

from .indicator_math import atr_values, kdj_values, macd_values, rsi_values


def _sequence(series: pd.Series) -> tuple[float | None, ...]:
    return tuple(
        None if pd.isna(value) else float(value)
        for value in series.tolist()
    )


def _series(
    values: tuple[float | None, ...], index: pd.Index, name: str
) -> pd.Series:
    return pd.Series(
        [float("nan") if value is None else value for value in values],
        index=index,
        dtype="float64",
        name=name,
    )


def macd(
    close: pd.Series,
    fast=12,
    slow=26,
    signal=9,
    *,
    fast_min_periods=0,
    slow_min_periods=0,
    signal_min_periods=0,
):
    """Canonical MACD with explicit EMA warm-up policy."""
    dif, dea, hist = macd_values(
        _sequence(close),
        fast=fast,
        slow=slow,
        signal=signal,
        fast_min_periods=fast_min_periods,
        slow_min_periods=slow_min_periods,
        signal_min_periods=signal_min_periods,
    )
    return pd.DataFrame(
        {
            "dif": _series(dif, close.index, "dif"),
            "dea": _series(dea, close.index, "dea"),
            "hist": _series(hist, close.index, "hist"),
        },
        index=close.index,
    )


def rsi(close: pd.Series, n: int = 14):
    """Wilder RSI with the V1 zero-loss fallback of 50."""
    values = rsi_values(_sequence(close), n)
    return _series(values, close.index, "rsi")


def kdj(df: pd.DataFrame, n=9):
    """Rolling RSV and K/D EMA(alpha=1/3), shared with Strategy V2."""
    k, d, j = kdj_values(
        _sequence(df["high"]),
        _sequence(df["low"]),
        _sequence(df["close"]),
        n,
    )
    return pd.DataFrame(
        {
            "k": _series(k, df.index, "k"),
            "d": _series(d, df.index, "d"),
            "j": _series(j, df.index, "j"),
        },
        index=df.index,
    )


def atr(df: pd.DataFrame, n=14):
    """Simple moving average of true range with min_periods=1."""
    values = atr_values(
        _sequence(df["high"]),
        _sequence(df["low"]),
        _sequence(df["close"]),
        n,
    )
    return _series(values, df.index, "atr")
