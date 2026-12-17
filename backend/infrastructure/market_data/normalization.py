"""Shared DataFrame normalization for market-data adapters."""
from __future__ import annotations

import pandas as pd

_RENAME = {
    "日期": "date", "时间": "datetime", "开盘": "open", "收盘": "close",
    "最高": "high", "最低": "low", "成交量": "volume", "成交额": "amount",
}


def normalize_ohlc(frame: pd.DataFrame, time_col: str) -> pd.DataFrame:
    """Normalize upstream OHLCV column names, types, ordering and duplicate timestamps."""
    frame = frame.rename(columns=_RENAME)
    if time_col not in frame.columns:
        raise ValueError(
            f"数据源返回异常：期望列 {time_col}，实际列 {list(frame.columns)[:10]}"
        )
    columns = [
        column for column in
        ("date", "datetime", "open", "close", "high", "low", "volume")
        if column in frame.columns
    ]
    frame = frame[columns].copy()
    frame[time_col] = pd.to_datetime(frame[time_col])
    for column in ("open", "close", "high", "low", "volume"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return (
        frame.dropna()
        .sort_values(time_col, kind="mergesort")
        .drop_duplicates(subset=[time_col], keep="last")
        .reset_index(drop=True)
    )


__all__ = ["normalize_ohlc"]
