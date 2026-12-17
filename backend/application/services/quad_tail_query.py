"""Application query for lightweight four-panel K-line tail refreshes."""
from __future__ import annotations

import math
from typing import Any

import pandas as pd


class QuadTailQueryService:
    """Build the established quad-tail response from bounded local history reads."""

    def __init__(
        self, *, fetch_comparison: Any, fetch_bond_tail: Any,
        fetch_index_tail: Any, fetch_stock_tail: Any, chart_tail: Any,
        chart_pool: Any, is_trading_time: Any,
    ) -> None:
        self._comparison = fetch_comparison
        self._bond_tail = fetch_bond_tail
        self._index_tail = fetch_index_tail
        self._stock_tail = fetch_stock_tail
        self._chart_tail = chart_tail
        self._pool = chart_pool
        self._is_trading_time = is_trading_time

    @staticmethod
    def _number(value: Any) -> float | None:
        try:
            result = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return result if math.isfinite(result) else None

    def query(self, code: str, period: str) -> dict[str, Any]:
        try:
            comparison = self._comparison().set_index("code")
            row = comparison.loc[code] if code in comparison.index else None
        except Exception:
            row = None

        info = {
            "bond_price": None, "bond_chg": None,
            "stock_price": None, "stock_chg": None,
        }
        stock_code = None
        if row is not None:
            info.update({
                "bond_price": self._number(row.get("price")),
                "bond_chg": self._number(row.get("chg_pct")),
                "stock_price": self._number(row.get("stock_price")),
                "stock_chg": self._number(row.get("stock_chg")),
            })
            raw_stock_code = row.get("stock_code")
            if raw_stock_code is not None and pd.notna(raw_stock_code):
                candidate = str(raw_stock_code).strip()
                if candidate:
                    stock_code = candidate

        jobs = {
            "bond": lambda: self._chart_tail(
                self._bond_tail(code, period), f"bond:{code}:{period}",
            ),
            "sh": lambda: self._chart_tail(
                self._index_tail("000001", period), f"index:000001:{period}",
            ),
            "cyb": lambda: self._chart_tail(
                self._index_tail("399006", period), f"index:399006:{period}",
            ),
        }
        if stock_code:
            jobs["stock"] = lambda: self._chart_tail(
                self._stock_tail(stock_code, period), f"stock:{stock_code}:{period}",
            )

        futures = {key: self._pool.submit(job) for key, job in jobs.items()}
        charts = {}
        for key, future in futures.items():
            try:
                charts[key] = future.result()
            except Exception:
                charts[key] = None
        return {
            "info": info, "charts": charts,
            "trading": bool(self._is_trading_time()),
        }


__all__ = ["QuadTailQueryService"]
