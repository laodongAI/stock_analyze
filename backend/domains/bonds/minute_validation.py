"""Pure validation rules for provider-sourced convertible-bond minute bars."""
from __future__ import annotations

import pandas as pd


def validate_minute_source_frame(
    raw, source: str, beg: str, end: str, normalizer,
) -> pd.DataFrame:
    """Validate normalized OHLCV bars before a provider fallback is accepted."""
    if raw is None or not isinstance(raw, pd.DataFrame) or raw.empty:
        raise ValueError(f"{source} 返回空分钟线")
    frame = normalizer(raw, "datetime")
    if frame.empty:
        raise ValueError(f"{source} 标准化后无有效分钟线")
    required = ["datetime", "open", "high", "low", "close", "volume"]
    if any(name not in frame.columns for name in required):
        raise ValueError(f"{source} 分钟线字段不完整")
    invalid = (
        (frame["high"] < frame["low"])
        | (frame["open"] < frame["low"])
        | (frame["open"] > frame["high"])
        | (frame["close"] < frame["low"])
        | (frame["close"] > frame["high"])
        | (frame["volume"] < 0)
    )
    if invalid.any():
        raise ValueError(
            f"{source} 分钟线存在 {int(invalid.sum())} 根OHLC/成交量异常bar"
        )
    if beg != "0":
        begin = pd.to_datetime(beg).normalize()
        finish = pd.to_datetime(end).normalize() + pd.Timedelta(days=1)
        frame = frame[
            (frame["datetime"] >= begin) & (frame["datetime"] < finish)
        ]
    frame = (
        frame.drop_duplicates("datetime")
        .sort_values("datetime")
        .reset_index(drop=True)
    )
    if frame.empty:
        raise ValueError(f"{source} 在请求日期窗口内无分钟线")
    return frame


__all__ = ["validate_minute_source_frame"]
