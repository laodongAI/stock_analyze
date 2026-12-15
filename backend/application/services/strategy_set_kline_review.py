"""Application use case for assembling strategy-set replay K-line review payloads."""
from __future__ import annotations

from typing import Any, Callable

import pandas as pd


class StrategySetKlineReviewService:
    def __init__(
        self, *, market_queries: Any, read_service: Any,
        bar_minutes: int, index_code: str,
        in_window: Callable, make_code_data: Callable,
        macd: Callable, rsi: Callable,
    ) -> None:
        self._market = market_queries
        self._reads = read_service
        self._bar_minutes = int(bar_minutes)
        self._index_code = str(index_code)
        self._in_window = in_window
        self._make_code_data = make_code_data
        self._macd = macd
        self._rsi = rsi

    @staticmethod
    def _column(values: Any, mask: Any) -> list:
        return [None if pd.isna(value) else round(float(value), 4)
                for value in values.to_numpy()[mask]]

    def get_kline(self, code: str, day: str, strategy_id: str | None = None,
                  version: int | None = None, source: str = "paper") -> dict[str, Any]:
        self._reads.ensure_schema()
        target = pd.Timestamp(day).normalize()
        code = str(code).zfill(6)
        day_text = str(target.date())
        period = str(self._bar_minutes)
        bars = self._market.minute_bars("bond", code, period)
        if bars is None or len(bars) == 0:
            raise ValueError(f"本地没有 {code} 的5分钟数据")
        stamps = pd.to_datetime(bars["datetime"])
        days = sorted(set(
            stamps[stamps < target + pd.Timedelta(days=1)].dt.strftime("%Y-%m-%d")
        ))[-20:]
        if not days or days[-1] != day_text:
            raise ValueError(f"{day_text} 没有 {code} 的5分钟数据")
        profile = self._market.bond_profile(code) or {}
        name = profile.get("name") or ""
        status = profile.get("status")
        stock_code = profile.get("stock_code")
        listing_date = profile.get("listing_date")
        stock_5m = (
            self._in_window(self._market.minute_bars("stock", stock_code, period), days)
            if stock_code else None
        )
        index_5m = self._in_window(
            self._market.minute_bars("index", self._index_code, period), days,
        )
        data = self._make_code_data(
            code, self._in_window(bars, days), stock_5m, index_5m,
            name=name, listing_date=listing_date, status=status, stock_code=stock_code,
        )
        if data is None:
            raise ValueError("5分钟Bar不足，无法构建决策帧")
        full = data.frame
        mask = (full["day"] == target).to_numpy()
        if not mask.any():
            raise ValueError(f"{day_text} 没有 {code} 的5分钟数据")
        close = full["close"]
        ma5, ma10, ma20 = (
            close.rolling(window, min_periods=window).mean()
            for window in (5, 10, 20)
        )
        macd_all = self._macd(close)
        times = [
            pd.Timestamp(value).strftime("%Y-%m-%d %H:%M:%S")
            for value in full["dt"].to_numpy()[mask]
        ]
        trades = self._reads.day_trades(source, strategy_id, version, code, day_text)
        marks: list[dict[str, Any]] = []
        in_pool = None
        if strategy_id:
            context = self._reads.kline_review_context(
                strategy_id, version, code, day_text, source,
            )
            marks, in_pool = context["marks"], context["in_pool"]
        return {
            "ok": True, "paper_only": True, "code": code,
            "name": name or data.name, "day": day_text, "times": times,
            "ohlc": [
                [round(float(open_), 4), round(float(close_), 4),
                 round(float(low), 4), round(float(high), 4)]
                for open_, close_, low, high in zip(
                    full["open"].to_numpy()[mask], full["close"].to_numpy()[mask],
                    full["low"].to_numpy()[mask], full["high"].to_numpy()[mask],
                    strict=True,
                )
            ],
            "volume": [round(float(value), 2) for value in full["volume"].to_numpy()[mask]],
            "indicators": {
                "ma5": self._column(ma5, mask), "ma10": self._column(ma10, mask),
                "ma20": self._column(ma20, mask),
                "dif": self._column(macd_all["dif"], mask),
                "dea": self._column(macd_all["dea"], mask),
                "hist": self._column(macd_all["hist"], mask),
                "kdj_k": self._column(full["k"], mask),
                "kdj_d": self._column(full["d"], mask),
                "kdj_j": self._column(full["j"], mask),
                "rsi": self._column(self._rsi(full["close"], 14), mask),
            },
            "trades": trades, "marks": marks, "in_pool": in_pool,
            "kdj15": {
                "k": self._column(full["k15l"], mask),
                "d": self._column(full["d15l"], mask),
                "j": self._column(full["j15l"], mask),
            },
        }


__all__ = ["StrategySetKlineReviewService"]
