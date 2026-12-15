"""Application use case for the fixed 5m execution / 30m trend comparison."""
from __future__ import annotations

from typing import Any, Mapping

import pandas as pd


class MacdExitComparisonService:
    def __init__(self, *, backtest_reads: Any, resample_minute: Any,
                 complete_higher_bars: Any, run_comparison: Any) -> None:
        self._reads = backtest_reads
        self._resample = resample_minute
        self._complete_higher_bars = complete_higher_bars
        self._run_comparison = run_comparison

    def run(self, code: str, body: Mapping[str, Any]) -> dict[str, Any]:
        period = str(body.get("period") or "5")
        if period != "5":
            raise ValueError("多周期卖飞归因实验固定使用5分钟执行Bar + 30分钟趋势Bar")
        start, end = body.get("start"), body.get("end")
        start_at = pd.Timestamp(start) if start else None
        end_at = pd.Timestamp(end) if end else None
        if end_at is not None and len(str(end).strip()) == 10:
            end_at += pd.Timedelta(days=1) - pd.Timedelta(microseconds=1)
        if start_at is not None and end_at is not None and start_at > end_at:
            raise ValueError("回测开始日期不能晚于结束日期")
        before = str(end_at) if end_at is not None else None
        primary = self._reads.load_minute_page(
            "bond", code, "5", before=before, limit=5000,
            inclusive=end_at is not None,
        )
        if primary is None or primary.empty:
            raise ValueError("本地没有该转债5分钟线，请先同步5分钟行情")
        if end_at is not None:
            primary = primary[pd.to_datetime(primary["datetime"]) <= end_at]
        higher = self._resample(primary, 30)
        higher = self._complete_higher_bars(primary, higher, base_bars=6)
        evaluation_bars = (
            int((pd.to_datetime(primary["datetime"]) >= start_at).sum())
            if start_at is not None else len(primary)
        )
        if evaluation_bars < 40:
            raise ValueError(f"回测区间5分钟有效K线不足40根：{evaluation_bars}")
        bond_name = self._reads.get_bond_name(code)
        result = self._run_comparison(
            primary, higher, code=code, name=bond_name or "",
            initial_cash=float(body.get("initial_cash", 100000)),
            position_pct=float(body.get("position_pct", 100)),
            start_at=str(start_at) if start_at is not None else None,
        )
        result["data_source"] = "local_minute_bar"
        trusted_ratio = (
            float(primary["volume_source"].notna().mean())
            if "volume_source" in primary.columns else 0.0
        )
        result["volume_quality"] = {
            "5m_trusted_ratio": trusted_ratio,
            "30m_trusted_ratio": trusted_ratio,
        }
        return result


__all__ = ["MacdExitComparisonService"]
