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
    previous_day: pd.DataFrame | None = None,
    position_ratio: float = 0.0,
) -> dict[str, Any]:
    """将统一的1m行情输入转换为已完成多周期Bar，并调用唯一策略决策器。"""
    bond_5m = resample_completed_bars(bond_1m, 5, now=now)
    bond_15m = resample_completed_bars(bond_1m, 15, now=now)
    stock_5m = resample_completed_bars(stock_1m, 5, now=now)
    cutoff = pd.Timestamp(now)
    market_completed = market_5m
    if market_5m is not None and not market_5m.empty and "datetime" in market_5m:
        market_completed = market_5m.copy()
        market_completed["datetime"] = pd.to_datetime(market_completed["datetime"], errors="coerce")
        market_completed = market_completed.dropna(subset=["datetime"])
        market_completed = market_completed[
            market_completed["datetime"] + pd.Timedelta(minutes=5) <= cutoff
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
    result = dict(decision)
    result["runtime"] = {
        "decision_at": str(pd.Timestamp(now)),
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
    previous_day: pd.DataFrame | None = None,
    position_ratio: float | Callable[[pd.Timestamp], float] = 0.0,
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
    if market is not None and "datetime" in market:
        market["datetime"] = pd.to_datetime(market["datetime"], errors="coerce")
        market = market.dropna(subset=["datetime"]).sort_values("datetime")
    for end in range(1, len(frame) + 1):
        current = frame.iloc[end - 1]["datetime"]
        if end > 1 and current.minute % step_minutes != 0:
            continue
        stock_prefix = stock[stock["datetime"] <= current] if stock is not None else None
        market_prefix = market[market["datetime"] <= current] if market is not None else None
        current_ratio = position_ratio(current) if callable(position_ratio) else position_ratio
        yield evaluate_paper_strategy(
            frame.iloc[:end], current + pd.Timedelta(minutes=1),
            stock_1m=stock_prefix, market_5m=market_prefix,
            previous_day=previous_day, position_ratio=float(current_ratio),
        )


def target_position_ratio(decision: dict[str, Any], current_ratio: float = 0.0) -> float:
    """把策略阶段映射为增量目标仓位；实盘与历史回放共用同一口径。"""
    current = min(1.0, max(0.0, float(current_ratio)))
    stage = str(decision.get("stage") or "")
    increments = {"probe_20pct": 0.20, "add_30pct": 0.30, "add_50pct": 0.50}
    return min(1.0, current + increments.get(stage, 0.0))
