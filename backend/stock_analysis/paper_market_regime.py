# -*- coding: utf-8 -*-
"""创业板指数对可转债盘中模拟的市场状态过滤器。

使用已完成的创业板指数K线计算MACD与量能状态。
MACD柱>0定义为红区，<0定义为绿区；零轴附近为中性。
这是风险过滤器，不将指数状态单独视为个券买卖信号。
"""
from __future__ import annotations

from typing import Any

import pandas as pd

from domains.market.indicators import macd


def evaluate_growth_index_regime(
    bars_15m: pd.DataFrame | None,
    bars_5m: pd.DataFrame | None = None,
    volume_ratio_threshold: float = 1.15,
) -> dict[str, Any]:
    def calc(frame: pd.DataFrame | None) -> dict[str, Any]:
        if frame is None or frame.empty or not {"datetime", "close", "volume"}.issubset(frame.columns):
            return {"available": False, "regime": "unknown", "reason": "指数行情缺失"}
        data = frame.copy()
        data["datetime"] = pd.to_datetime(data["datetime"], errors="coerce")
        data["close"] = pd.to_numeric(data["close"], errors="coerce")
        data["volume"] = pd.to_numeric(data["volume"], errors="coerce")
        data = data.dropna(subset=["datetime", "close", "volume"]).sort_values("datetime")
        if len(data) < 35:
            return {"available": False, "regime": "unknown", "reason": "指数K线不足35根"}
        values = macd(data["close"])
        hist = float(values["hist"].iloc[-1])
        base = data["volume"].shift(1).rolling(20, min_periods=8).median().iloc[-1]
        ratio = float(data["volume"].iloc[-1] / base) if pd.notna(base) and base > 0 else 0.0
        return {
            "available": True,
            "regime": "red" if hist > 0 else "green" if hist < 0 else "zero",
            "hist": hist,
            "dif": float(values["dif"].iloc[-1]),
            "dea": float(values["dea"].iloc[-1]),
            "volume_ratio": ratio,
            "volume_confirmed": ratio >= volume_ratio_threshold,
            "datetime": str(data["datetime"].iloc[-1]),
        }

    fifteen = calc(bars_15m)
    five = calc(bars_5m)
    risk_off = fifteen["available"] and fifteen["regime"] == "green"
    buy_environment = (
        fifteen["available"] and fifteen["regime"] == "red"
        and fifteen["volume_confirmed"]
    )
    five_node_warning = five["available"] and five["regime"] == "green"
    if risk_off:
        reason = "创业板指数15分钟MACD处于绿区，暂停新开仓和追加仓位，持仓进入风险复核"
    elif not fifteen["available"]:
        reason = "创业板指数15分钟数据不可用，禁止启动依赖指数环境的新开仓策略"
    elif buy_environment:
        reason = "创业板指数15分钟MACD处于红区且放量，允许继续寻找个券买点"
    else:
        reason = "创业板指数尚未同时满足15分钟MACD红区与放量，等待确认"
    if five_node_warning:
        reason += "；创业板指数5分钟MACD处于绿区，需重点关注5分钟变盘节点"
    return {
        "available": fifteen["available"],
        "buy_environment": bool(buy_environment),
        "risk_off": bool(risk_off),
        "five_minute_warning": bool(five_node_warning),
        "index_15m": fifteen,
        "index_5m": five,
        "reason": reason,
        "rule_version": "chinext_macd_regime_v1",
    }
