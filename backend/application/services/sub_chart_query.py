"""Application query for independent stock/index sub-chart panels."""
from __future__ import annotations

from typing import Any


class SubChartQueryService:
    def __init__(self, *, stock_page: Any, index_page: Any,
                 chart_payload: Any, max_bars_by_period: dict,
                 supported_periods: tuple[str, ...]) -> None:
        self._stock_page = stock_page
        self._index_page = index_page
        self._chart_payload = chart_payload
        self._max_bars = dict(max_bars_by_period)
        self._periods = frozenset(supported_periods)

    def query(self, kind: str, code: str, period: str) -> dict[str, Any]:
        if period not in self._periods:
            raise ValueError(f"不支持的周期 {period}")
        max_bars = self._max_bars.get(period, 800)
        if kind == "stock":
            if not code:
                raise ValueError("正股需要 code")
            frame, has_more = self._stock_page(code, period, max_bars)
        elif kind == "sh":
            frame, has_more = self._index_page("000001", period, max_bars)
        elif kind == "cyb":
            frame, has_more = self._index_page("399006", period, max_bars)
        elif kind == "sz":
            frame, has_more = self._index_page("399001", period, max_bars)
        else:
            raise ValueError(f"不支持的 kind {kind}")
        chart = self._chart_payload(frame, max_bars=max_bars)
        timestamps = chart.get("timestamps") or []
        return {
            **chart, "has_more": has_more,
            "next_before": timestamps[0] if timestamps else None,
        }


__all__ = ["SubChartQueryService"]
