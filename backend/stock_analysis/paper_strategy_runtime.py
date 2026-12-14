# -*- coding: utf-8 -*-
"""统一策略运行时：实时模拟与历史回放共用同一份因果决策逻辑。"""
from __future__ import annotations

from typing import Any, Callable, Iterator

import pandas as pd

from .paper_bar_adapter import resample_completed_bars
from .paper_intraday_rules import evaluate_intraday


def evaluate_paper_strategy(
    bond_1m: pd.DataFrame | None,
    now,
    *,
    stock_1m: pd.DataFrame | None = None,
    market_5m: pd.DataFrame | None = None,
    market_15m: pd.DataFrame | None = None,
    previous_day: pd.DataFrame | None = None,
    strategy_config: dict[str, Any] | None = None,
    position_ratio: float = 0.0,
) -> dict[str, Any]:
    """将统一的1m行情输入转换为已完成多周期Bar，并调用唯一策略决策器。"""
    cutoff = pd.Timestamp(now)
    bond_completed = bond_1m.copy() if bond_1m is not None else pd.DataFrame()
    if not bond_completed.empty and "datetime" in bond_completed:
        bond_completed["datetime"] = pd.to_datetime(bond_completed["datetime"], errors="coerce")
        bond_completed = bond_completed.dropna(subset=["datetime"])
        bond_completed = bond_completed[
            bond_completed["datetime"] + pd.Timedelta(minutes=1) <= cutoff
        ]
    stock_completed = stock_1m.copy() if stock_1m is not None else None
    if stock_completed is not None and not stock_completed.empty and "datetime" in stock_completed:
        stock_completed["datetime"] = pd.to_datetime(stock_completed["datetime"], errors="coerce")
        stock_completed = stock_completed.dropna(subset=["datetime"])
        stock_completed = stock_completed[
            stock_completed["datetime"] + pd.Timedelta(minutes=1) <= cutoff
        ]
    bond_5m = resample_completed_bars(bond_completed, 5, now=now)
    bond_15m = resample_completed_bars(bond_completed, 15, now=now)
    stock_5m = resample_completed_bars(stock_completed, 5, now=now)
    market_completed = market_5m
    if market_5m is not None and not market_5m.empty and "datetime" in market_5m:
        market_completed = market_5m.copy()
        market_completed["datetime"] = pd.to_datetime(market_completed["datetime"], errors="coerce")
        market_completed = market_completed.dropna(subset=["datetime"])
        market_completed = market_completed[
            market_completed["datetime"] + pd.Timedelta(minutes=5) <= cutoff
        ]
    market_15m_completed = market_15m
    if market_15m is not None and not market_15m.empty and "datetime" in market_15m:
        market_15m_completed = market_15m.copy()
        market_15m_completed["datetime"] = pd.to_datetime(market_15m_completed["datetime"], errors="coerce")
        market_15m_completed = market_15m_completed.dropna(subset=["datetime"])
        market_15m_completed = market_15m_completed[
            market_15m_completed["datetime"] + pd.Timedelta(minutes=15) <= cutoff
        ]
    previous_completed = previous_day
    if previous_day is not None and not previous_day.empty:
        previous_completed = previous_day.copy()
        date_column = "datetime" if "datetime" in previous_completed else "date"
        if date_column in previous_completed:
            previous_completed[date_column] = pd.to_datetime(previous_completed[date_column], errors="coerce")
            previous_completed = previous_completed[
                previous_completed[date_column].dt.normalize() < cutoff.normalize()
            ]
    decision = evaluate_intraday(
        bond_15m, bond_5m, stock_5m=stock_5m,
        previous_day=previous_completed, market_5m=market_completed,
        position_ratio=position_ratio,
    )
    market_gate = None
    if strategy_config is not None:
        from .paper_market_regime import evaluate_growth_index_regime
        market_gate = evaluate_growth_index_regime(market_15m_completed, market_completed)
        latest_index_at = (market_gate.get("index_15m") or {}).get("datetime")
        if market_gate.get("available") and latest_index_at:
            index_stamp = pd.Timestamp(latest_index_at)
            age = (cutoff - index_stamp).total_seconds() / 60
            if age > 30:
                market_gate["available"] = False
                market_gate["buy_environment"] = False
                market_gate["reason"] = f"创业板指数15分钟数据陈旧{age:.1f}分钟"
        if decision.get("action") == "BUY" and not market_gate.get("buy_environment"):
            decision["action"] = "HOLD"
            decision["reason"] = str(decision.get("reason") or "") + "；" + str(
                market_gate.get("reason") or "创业板指数环境未确认，禁止开仓"
            )
    fusion_result = None
    if strategy_config is not None:
        try:
            from . import strategy_fusion
            fusion_result = strategy_fusion.build_fusion_signals(
                bond_completed, strategy_config, stock_bars=stock_completed
            )
            fusion_entry = bool(fusion_result["entry"].iloc[-1]) if len(fusion_result["entry"]) else False
            fusion_exit = bool(fusion_result["exit_sig"].iloc[-1]) if len(fusion_result["exit_sig"]) else False
            if decision.get("action") == "BUY" and not fusion_entry:
                decision["action"] = "HOLD"
                decision["reason"] = str(decision.get("reason") or "") + "；融合策略入场条件未确认"
            elif decision.get("action") != "SELL" and fusion_exit:
                decision["action"] = "SELL"
                decision["stage"] = "fusion_exit"
                decision["score"] = 1.0
                decision["reason"] = "融合策略退出条件确认"
        except Exception as exc:
            fusion_result = None
            if decision.get("action") == "BUY":
                decision["action"] = "HOLD"
                decision["reason"] = str(decision.get("reason") or "") + f"；融合策略评估失败，禁止开仓：{exc}"
    result = dict(decision)
    latest_row = bond_completed.iloc[-1] if not bond_completed.empty else None
    fusion_score = (
        float(fusion_result["score"].iloc[-1])
        if fusion_result is not None and len(fusion_result.get("score", [])) else None
    )
    result["runtime"] = {
        "decision_at": str(pd.Timestamp(now)),
        "signal_bar_at": str(latest_row["datetime"]) if latest_row is not None else None,
        "signal_price": float(latest_row["close"]) if latest_row is not None else None,
        "fusion_available": fusion_result is not None if strategy_config is not None else None,
        "market_gate": market_gate,
        "fusion_entry": (
            bool(fusion_result["entry"].iloc[-1])
            if fusion_result is not None and len(fusion_result["entry"]) else False
        ),
        "fusion_exit": (
            bool(fusion_result["exit_sig"].iloc[-1])
            if fusion_result is not None and len(fusion_result["exit_sig"]) else False
        ),
        "fusion_score": fusion_score,
        "bond_5m_bars": len(bond_5m),
        "bond_15m_bars": len(bond_15m),
        "stock_5m_bars": len(stock_5m),
        "market_5m_bars": len(market_completed) if market_completed is not None else 0,
        "rule_version": result.get("evidence", {}).get("rule_version"),
        "data_mode": "shared_causal_runtime",
    }
    return result


def iter_historical_decisions(
    bond_1m: pd.DataFrame,
    *,
    stock_1m: pd.DataFrame | None = None,
    market_5m: pd.DataFrame | None = None,
    market_15m: pd.DataFrame | None = None,
    previous_day: pd.DataFrame | None = None,
    position_ratio: float | Callable[[pd.Timestamp], float] = 0.0,
    strategy_config: dict[str, Any] | None = None,
    step_minutes: int = 5,
) -> Iterator[dict[str, Any]]:
    """按时间顺序回放；每个时点只向决策器提供当时及之前的行情。

    回放时点为1m Bar结束后，逐步截断输入以确保不读取未来数据。
    """
    if step_minutes < 1 or step_minutes > 15:
        raise ValueError("step_minutes必须在1到15之间")
    if bond_1m is None or bond_1m.empty or "datetime" not in bond_1m:
        return
    frame = bond_1m.copy()
    frame["datetime"] = pd.to_datetime(frame["datetime"], errors="coerce")
    frame = frame.dropna(subset=["datetime"]).sort_values("datetime")
    frame = frame.drop_duplicates("datetime", keep="last").reset_index(drop=True)
    stock = stock_1m.copy() if stock_1m is not None else None
    if stock is not None and "datetime" in stock:
        stock["datetime"] = pd.to_datetime(stock["datetime"], errors="coerce")
        stock = stock.dropna(subset=["datetime"]).sort_values("datetime")
    market = market_5m.copy() if market_5m is not None else None
    market15 = market_15m.copy() if market_15m is not None else None
    if market is not None and "datetime" in market:
        market["datetime"] = pd.to_datetime(market["datetime"], errors="coerce")
        market = market.dropna(subset=["datetime"]).sort_values("datetime")
    if market15 is not None and "datetime" in market15:
        market15["datetime"] = pd.to_datetime(market15["datetime"], errors="coerce")
        market15 = market15.dropna(subset=["datetime"]).sort_values("datetime")
    for end in range(1, len(frame) + 1):
        current = frame.iloc[end - 1]["datetime"]
        if end > 1 and current.minute % step_minutes != 0:
            continue
        stock_prefix = stock[stock["datetime"] <= current] if stock is not None else None
        market_prefix = market[market["datetime"] <= current] if market is not None else None
        market15_prefix = market15[market15["datetime"] <= current] if market15 is not None else None
        current_ratio = position_ratio(current) if callable(position_ratio) else position_ratio
        yield evaluate_paper_strategy(
            frame.iloc[:end], current + pd.Timedelta(minutes=1),
            stock_1m=stock_prefix, market_5m=market_prefix,
            market_15m=market15_prefix, previous_day=previous_day,
            strategy_config=strategy_config,
            position_ratio=float(current_ratio),
        )


def target_position_ratio(decision: dict[str, Any], current_ratio: float = 0.0) -> float:
    """把策略阶段映射为增量目标仓位；实盘与历史回放共用同一口径。"""
    current = min(1.0, max(0.0, float(current_ratio)))
    stage = str(decision.get("stage") or "")
    increments = {"probe_20pct": 0.20, "add_30pct": 0.30, "add_50pct": 0.50}
    if current <= 0 and stage in increments:
        return 0.20
    return min(1.0, current + increments.get(stage, 0.0))
