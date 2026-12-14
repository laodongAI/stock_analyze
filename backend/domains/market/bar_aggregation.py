"""Pure OHLCV aggregation policies for market bars."""
from __future__ import annotations

import pandas as pd


def resample_minute_from5(frame: pd.DataFrame, to_min: int) -> pd.DataFrame:
    """Aggregate stored 5-minute bars into a larger intraday bar interval."""
    if frame is None or frame.empty:
        return frame
    tmp = frame[["open", "high", "low", "close", "volume"]].copy()
    tmp["datetime"] = (
        (frame["datetime"] - pd.Timedelta(seconds=1)).dt.floor(f"{int(to_min)}min")
        + pd.Timedelta(minutes=int(to_min))
    )
    result = (
        tmp.groupby("datetime", as_index=False)
        .agg(
            open=("open", "first"), high=("high", "max"), low=("low", "min"),
            close=("close", "last"), volume=("volume", "sum"),
        )
        .sort_values("datetime").reset_index(drop=True)
    )
    result["date"] = result["datetime"].dt.normalize()
    return result


def resample_weekly(frame: pd.DataFrame) -> pd.DataFrame:
    """Aggregate daily bars into natural weeks, labelled by the last trading date."""
    if frame is None or frame.empty:
        return frame
    tmp = frame[["date", "open", "high", "low", "close", "volume"]].copy()
    tmp["_week"] = frame["date"] - pd.to_timedelta(frame["date"].dt.dayofweek, unit="D")
    result = (
        tmp.groupby("_week", as_index=False)
        .agg(
            date=("date", "max"), open=("open", "first"), high=("high", "max"),
            low=("low", "min"), close=("close", "last"), volume=("volume", "sum"),
        )
        .drop(columns="_week")
        .sort_values("date").reset_index(drop=True)
    )
    return result[["date", "open", "close", "high", "low", "volume"]]


__all__ = ["resample_minute_from5", "resample_weekly"]
