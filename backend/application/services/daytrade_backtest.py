"""Application use case for the V1 intraday T+0 backtest endpoint."""
from __future__ import annotations

from typing import Any

import pandas as pd


class DaytradeBacktestError(RuntimeError):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


class DaytradeBacktestService:
    def __init__(
        self, *, validate_code: Any, best_variant: Any, variant_kwargs: Any,
        fetch_bond_minute: Any, fetch_index_minute: Any,
        bond_stock_mapping: Any, fetch_stock_kline: Any,
        run_backtest: Any, bond_cost: Any, timestamp: Any, is_na: Any,
        logger: Any,
    ) -> None:
        self._validate_code = validate_code
        self._best_variant = best_variant
        self._variant_kwargs = variant_kwargs
        self._bond_minute = fetch_bond_minute
        self._index_minute = fetch_index_minute
        self._bond_stock_mapping = bond_stock_mapping
        self._stock_kline = fetch_stock_kline
        self._run_backtest = run_backtest
        self._bond_cost = bond_cost
        self._timestamp = timestamp
        self._is_na = is_na
        self._log = logger

    def run(self, body: dict[str, Any]) -> dict[str, Any]:
        code = str(body.get("code", "")).strip()
        error = self._validate_code(code)
        if error:
            raise DaytradeBacktestError(error)
        period = str(body.get("period", "5"))
        if period not in ("1", "5"):
            raise DaytradeBacktestError("日内回放仅支持 1 或 5 分钟周期")
        chosen = self._best_variant()
        variant_id = str(body.get("force_variant", "")).strip() or chosen["variant"]
        variant_kwargs = self._variant_kwargs(variant_id)
        cash = float(body.get("cash", 100000))
        if cash < 1000:
            raise DaytradeBacktestError("资金需 >= 1000")

        frame = self._bond_minute(code, period)
        if frame.empty:
            raise DaytradeBacktestError("无分钟数据，请先在图表页加载该转债", 404)
        day = str(body.get("date", "")).strip() or str(frame["date"].max().date())
        day_ts = self._timestamp(day)
        day_frame = frame[frame["date"] == day_ts].reset_index(drop=True)
        if len(day_frame) < 20:
            raise DaytradeBacktestError(
                f"{day} 当日 bar 不足（{len(day_frame)} 根），换一天或先沉淀数据"
            )

        def same_day(group):
            group = group[group["date"] == day_ts].reset_index(drop=True)
            return group if len(group) >= 20 else None

        index_frame = same_day(self._index_minute("000001", period))
        try:
            stock_code = self._bond_stock_mapping(code).get("stock_code")
            stock_frame = same_day(self._stock_kline(stock_code, period)) if stock_code else None
        except Exception:
            stock_frame = None

        result = self._run_backtest(
            day_frame, code, index_frame, stock_frame, self._bond_cost,
            initial_cash=cash, **variant_kwargs,
        )
        trades = result.trades.copy()
        for column in ("entry_time", "exit_time"):
            if column in trades:
                trades[column] = trades[column].astype(str)
        step = max(1, len(result.equity) // 400)

        from stock_analysis.indicators import kdj, rsi, macd
        macd_values = macd(day_frame["close"])
        kdj_values = kdj(day_frame)
        rsi_values = rsi(day_frame["close"], 14)
        moving_averages = {
            window: day_frame["close"].rolling(window, min_periods=1).mean().round(4)
            for window in (5, 10, 20)
        }
        kline = [
            [str(timestamp), round(float(open_), 4), round(float(close), 4),
             round(float(high), 4), round(float(low), 4), float(volume)]
            for timestamp, open_, close, high, low, volume in zip(
                day_frame["datetime"], day_frame["open"], day_frame["close"],
                day_frame["high"], day_frame["low"], day_frame["volume"], strict=True,
            )
        ]
        indicators = {
            f"ma{window}": [
                None if self._is_na(value) else round(float(value), 4)
                for value in moving_averages[window]
            ] for window in (5, 10, 20)
        }
        indicators.update({
            "dif": [round(float(value), 4) for value in macd_values["dif"]],
            "dea": [round(float(value), 4) for value in macd_values["dea"]],
            "hist": [round(float(value), 4) for value in macd_values["hist"]],
            "kdj_k": [round(float(value), 2) for value in kdj_values["k"]],
            "kdj_d": [round(float(value), 2) for value in kdj_values["d"]],
            "kdj_j": [round(float(value), 2) for value in kdj_values["j"]],
            "rsi": [round(float(value), 2) for value in rsi_values],
        })
        return {
            "ok": True, "day": day, "period": period, "bars": int(len(day_frame)),
            "metrics": result.metrics,
            "equity": [[str(timestamp), round(float(value), 2)]
                       for timestamp, value in result.equity.iloc[::step].items()],
            "trades": trades.round(4).to_dict("records"),
            "kline": kline, "indicators": indicators,
            "auto_strategy": {
                "variant": variant_id, "days": chosen["days"],
                "avg_ret": chosen["avg_ret"], "win_rate": chosen["win_rate"],
                "note": "系统按近窗口各内置变体的回放账本自动选用；每日收盘后自动复盘评估池并重评分（自我完善闭环）",
            },
        }


__all__ = ["DaytradeBacktestService", "DaytradeBacktestError"]
