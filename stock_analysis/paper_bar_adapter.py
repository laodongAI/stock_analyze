# -*- coding: utf-8 -*-
"""盘中模拟策略行情适配器：统一从1分钟Bar生成已完成的5/15分钟Bar。"""
from __future__ import annotations

import pandas as pd


OHLCV_AGG = {
    "open": "first", "high": "max", "low": "min",
    "close": "last", "volume": "sum",
}


def resample_completed_bars(
    bars: pd.DataFrame | None,
    period_minutes: int,
    now=None,
) -> pd.DataFrame:
    """将1分钟行情聚合为已完成Bar；时间戳视为Bar起始时刻。

    不完整聚合区间、缺少OHLCV字段、无效时间或未来数据均不会输出。
    """
    if period_minutes not in (5, 15):
        raise ValueError("period_minutes仅支持5或15")
    required = {"datetime", *OHLCV_AGG}
    if bars is None or bars.empty or not required.issubset(bars.columns):
        return pd.DataFrame(columns=["datetime", *OHLCV_AGG])
    frame = bars.loc[:, ["datetime", *OHLCV_AGG]].copy()
    frame["datetime"] = pd.to_datetime(frame["datetime"], errors="coerce")
    for column in OHLCV_AGG:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame = frame.dropna(subset=list(required)).sort_values("datetime")
    if frame.empty:
        return pd.DataFrame(columns=["datetime", *OHLCV_AGG])
    frame = frame.drop_duplicates("datetime", keep="last").set_index("datetime")
    result = frame.resample(
        f"{period_minutes}min", origin="start_day", label="left", closed="left"
    ).agg(OHLCV_AGG)
    counts = frame["close"].resample(
        f"{period_minutes}min", origin="start_day", label="left", closed="left"
    ).count()
    result = result[counts == period_minutes].dropna().reset_index()
    if now is not None:
        current = pd.Timestamp(now)
        stamps = pd.to_datetime(result["datetime"])
        # 只有聚合区间结束后才能作为已完成Bar使用。
        result = result[stamps + pd.Timedelta(minutes=period_minutes) <= current]
    return result.reset_index(drop=True)
