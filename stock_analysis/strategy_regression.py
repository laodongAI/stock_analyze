# -*- coding: utf-8 -*-
"""与实时模拟共用决策器的历史逐Bar回归执行器。"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from .paper_strategy_runtime import iter_historical_decisions, target_position_ratio


def run_intraday_regression(
    bond_1m: pd.DataFrame,
    *,
    stock_1m: pd.DataFrame | None = None,
    market_5m: pd.DataFrame | None = None,
    market_15m: pd.DataFrame | None = None,
    previous_day: pd.DataFrame | None = None,
    strategy_config: dict[str, Any] | None = None,
    max_position_quantity: int | None = None,
    initial_cash: float = 100_000.0,
    commission: float = 0.0005,
    min_commission: float = 5.0,
    slippage: float = 0.001,
    lot_size: int = 10,
    step_minutes: int = 5,
) -> dict[str, Any]:
    """历史回放：收盘确认信号、下一可执行1m Bar开盘成交、分阶段调整目标仓位。"""
    if initial_cash <= 0 or not np.isfinite(initial_cash):
        raise ValueError("initial_cash必须为正数")
    if not 0 <= commission <= 0.02 or min_commission < 0:
        raise ValueError("手续费参数无效")
    if not 0 <= slippage <= 0.2 or lot_size <= 0:
        raise ValueError("滑点或最小交易单位无效")
    if max_position_quantity is not None:
        max_position_quantity = int(max_position_quantity)
        if max_position_quantity < 50 or max_position_quantity % lot_size:
            raise ValueError("max_position_quantity必须至少50张且为最小交易单位整数倍")
    required = {"datetime", "open", "high", "low", "close", "volume"}
    if bond_1m is None or bond_1m.empty or not required.issubset(bond_1m.columns):
        raise ValueError("历史转债1分钟行情缺失或字段不完整")
    bars = bond_1m.copy()
    bars["datetime"] = pd.to_datetime(bars["datetime"], errors="coerce")
    bars = bars.dropna(subset=["datetime"]).sort_values("datetime")
    bars = bars.drop_duplicates("datetime", keep="last").reset_index(drop=True)
    if len(bars) < 60:
        raise ValueError("历史行情不足60根1分钟Bar")
    cash = float(initial_cash)
    quantity = 0
    average_cost = 0.0
    total_entry_fees = 0.0
    entry_at = None
    entry_reason = ""
    trades: list[dict[str, Any]] = []
    equity_rows: list[dict[str, Any]] = []
    fills = 0
    no_fills = 0
    position_ratio = 0.0
    execution_snapshots: dict[int, tuple[float, int]] = {}

    def ratio_provider(_at):
        return position_ratio

    decisions = iter_historical_decisions(
        bars, stock_1m=stock_1m, market_5m=market_5m,
        market_15m=market_15m,
        previous_day=previous_day, position_ratio=ratio_provider,
        strategy_config=strategy_config, step_minutes=step_minutes,
    )
    index = 0
    for decision in decisions:
        decision_at = pd.Timestamp(decision["runtime"]["decision_at"])
        while index < len(bars) and pd.Timestamp(bars.iloc[index]["datetime"]) < decision_at:
            index += 1
        if index >= len(bars):
            no_fills += int(decision.get("action") in ("BUY", "SELL"))
            break
        action = decision.get("action")
        if action == "BUY":
            target_ratio = target_position_ratio(decision, position_ratio)
            if target_ratio > position_ratio:
                row = bars.iloc[index]
                price = float(row["open"]) * (1 + slippage)
                if max_position_quantity is None:
                    equity = cash + quantity * float(row["open"])
                    target_value = equity * target_ratio
                    target_qty = int(target_value / (price * (1 + commission)) // lot_size) * lot_size
                else:
                    target_qty = int(max_position_quantity * target_ratio // lot_size) * lot_size
                add_qty = max(0, target_qty - quantity)
                if add_qty >= lot_size:
                    gross = add_qty * price
                    fee = max(min_commission, gross * commission)
                    if gross + fee <= cash:
                        cash -= gross + fee
                        average_cost = (
                            (average_cost * quantity + gross + fee) / (quantity + add_qty)
                        )
                        quantity += add_qty
                        total_entry_fees += fee
                        if entry_at is None:
                            entry_at = row["datetime"]
                            entry_reason = str(decision.get("reason") or "")
                        fills += 1
                    else:
                        no_fills += 1
        elif action == "SELL" and quantity >= lot_size:
            row = bars.iloc[index]
            price = float(row["open"]) * (1 - slippage)
            gross = quantity * price
            fee = max(min_commission, gross * commission)
            proceeds = gross - fee
            pnl = proceeds - average_cost * quantity
            cash += proceeds
            trades.append({
                "entry_time": str(entry_at), "exit_time": str(row["datetime"]),
                "entry_cost": round(average_cost, 6), "exit_price": round(price, 6),
                "quantity": quantity, "pnl": round(pnl, 2),
                "return": round(pnl / (average_cost * quantity), 6),
                "entry_reason": entry_reason, "exit_reason": str(decision.get("reason") or ""),
                "exit_fee": round(fee, 4),
            })
            quantity = 0
            average_cost = 0.0
            total_entry_fees = 0.0
            entry_at = None
            entry_reason = ""
            fills += 1
        position_ratio = (
            min(1.0, quantity / max_position_quantity)
            if max_position_quantity else
            quantity * float(bars.iloc[index]["close"]) /
            max(cash + quantity * float(bars.iloc[index]["close"]), 1e-9)
        )
        execution_snapshots[index] = (cash, quantity)
    mark_cash, mark_quantity = float(initial_cash), 0
    for bar_index, row in enumerate(bars.itertuples(index=False)):
        if bar_index in execution_snapshots:
            mark_cash, mark_quantity = execution_snapshots[bar_index]
        market_value = mark_quantity * float(row.close)
        equity_rows.append({"datetime": str(row.datetime), "equity": mark_cash + market_value})
    equity = pd.DataFrame(equity_rows)
    values = equity["equity"].astype(float) if not equity.empty else pd.Series([initial_cash])
    peak = values.cummax()
    drawdown = values / peak - 1
    closed = pd.DataFrame(trades)
    wins = int((closed["pnl"] > 0).sum()) if not closed.empty else 0
    gross_profit = float(closed.loc[closed.pnl > 0, "pnl"].sum()) if not closed.empty else 0.0
    gross_loss = abs(float(closed.loc[closed.pnl < 0, "pnl"].sum())) if not closed.empty else 0.0
    final_equity = float(values.iloc[-1])
    return {
        "metrics": {
            "initial_cash": round(initial_cash, 2),
            "final_equity": round(final_equity, 2),
            "total_return": round(final_equity / initial_cash - 1, 6),
            "closed_trades": len(trades), "win_rate": round(wins / len(trades), 6) if trades else 0.0,
            "profit_factor": round(gross_profit / gross_loss, 6) if gross_loss else None,
            "max_drawdown": round(float(drawdown.min()), 6),
            "fills": fills, "no_fills": no_fills,
            "open_quantity": quantity,
        },
        "trades": trades,
        "equity": equity.to_dict("records"),
        "data_range": [str(bars.datetime.iloc[0]), str(bars.datetime.iloc[-1])],
        "bars": len(bars),
        "execution_model": {
            "signal": "completed_bar_close",
            "fill": "next_executable_1m_open",
            "commission": commission, "minimum_commission": min_commission,
            "slippage": slippage, "lot_size": lot_size,
            "strategy_runtime": "paper_strategy_runtime",
        },
    }
