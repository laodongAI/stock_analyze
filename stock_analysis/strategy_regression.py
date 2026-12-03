# -*- coding: utf-8 -*-
"""历史策略回归：与实时模拟共用因果决策和Bar成交约束。"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from .paper_execution import (
    calculate_bar_fill, calculate_risk_limited_target_quantity,
    validate_bond_price_band, validate_next_completed_bar,
)
from .paper_strategy_runtime import iter_historical_decisions, target_position_ratio


def run_intraday_regression(
    bond_1m: pd.DataFrame,
    *,
    stock_1m: pd.DataFrame | None = None,
    market_5m: pd.DataFrame | None = None,
    market_15m: pd.DataFrame | None = None,
    previous_day: pd.DataFrame | None = None,
    daily_bars: pd.DataFrame | None = None,
    listing_date: str | None = None,
    bond_status: str | None = None,
    strategy_config: dict[str, Any] | None = None,
    max_position_quantity: int | None = None,
    initial_cash: float = 100_000.0,
    commission: float = 0.0005,
    min_commission: float = 5.0,
    slippage: float = 0.001,
    lot_size: int = 10,
    max_participation: float = 0.05,
    order_valid_minutes: int = 3,
    stop_loss_pct: float = 0.02,
    max_single_position_ratio: float = 0.5,
    max_total_exposure: float = 0.5,
    max_daily_loss_ratio: float = 0.03,
    max_trade_risk_ratio: float = 0.02,
    step_minutes: int = 5,
) -> dict[str, Any]:
    """逐Bar回放：信号确认后只在有效期内尝试后续已完成Bar，模拟部分成交和费用。"""
    if initial_cash <= 0 or not np.isfinite(initial_cash):
        raise ValueError("initial_cash必须为正数")
    if not 0 <= commission <= 0.02 or min_commission < 0:
        raise ValueError("手续费参数无效")
    if not 0 <= slippage <= 0.2 or lot_size <= 0:
        raise ValueError("滑点或最小交易单位无效")
    if not 0 < max_participation <= 0.2 or not 1 <= order_valid_minutes <= 15:
        raise ValueError("成交参与率或委托有效期无效")
    stop_loss = float(stop_loss_pct)
    if 1 < stop_loss <= 50:
        stop_loss /= 100.0
    if not 0 < stop_loss <= 0.5:
        raise ValueError("策略止损比例必须在0至50%之间")
    if not 0 < max_single_position_ratio <= 1 or not 0 < max_total_exposure <= 1:
        raise ValueError("单券/总仓位上限必须在0至100%之间")
    if max_single_position_ratio > max_total_exposure:
        raise ValueError("单券仓位上限不能大于总仓位上限")
    if not 0 < max_daily_loss_ratio <= 0.1 or not 0 < max_trade_risk_ratio <= 0.02:
        raise ValueError("单日亏损保护或单笔风险预算无效")
    if max_position_quantity is not None:
        max_position_quantity = int(max_position_quantity)
        if max_position_quantity < 50 or max_position_quantity % lot_size:
            raise ValueError("max_position_quantity必须至少50张且为最小交易单位整数倍")
    required = {"datetime", "open", "high", "low", "close", "volume",
                "volume_source", "volume_unit", "volume_mode", "volume_period"}
    if bond_1m is None or bond_1m.empty or not required.issubset(bond_1m.columns):
        raise ValueError("历史转债1分钟行情缺失OHLCV或可信成交量元数据")
    bars = bond_1m.copy()
    bars["datetime"] = pd.to_datetime(bars["datetime"], errors="coerce")
    bars = bars.dropna(subset=["datetime"]).sort_values("datetime")
    bars = bars.drop_duplicates("datetime", keep="last").reset_index(drop=True)
    if len(bars) < 60:
        raise ValueError("历史行情不足60根1分钟Bar")

    daily = daily_bars.copy() if daily_bars is not None else pd.DataFrame()
    if not daily.empty and {"date", "close"}.issubset(daily.columns):
        daily["date"] = pd.to_datetime(daily["date"], errors="coerce").dt.normalize()
        daily["close"] = pd.to_numeric(daily["close"], errors="coerce")
        daily = daily.dropna(subset=["date", "close"]).sort_values("date")

    def previous_close_for(bar_at: pd.Timestamp) -> float | None:
        if daily.empty:
            return None
        day = pd.Timestamp(bar_at).normalize()
        prior = daily[daily["date"] < day]
        if prior.empty:
            return None
        return float(prior.iloc[-1]["close"])

    cash = float(initial_cash)
    quantity = 0
    average_cost = 0.0
    entry_fee_total = 0.0
    entry_at = None
    entry_reason = ""
    cycle_entry_quantity = 0
    cycle_entry_fee = 0.0
    cycle_realized_pnl = 0.0
    cycle_exit_fee = 0.0
    cycle_exit_value = 0.0
    cycle_exit_quantity = 0
    trades: list[dict[str, Any]] = []
    fill_records: list[dict[str, Any]] = []
    signal_records: list[dict[str, Any]] = []
    equity_rows: list[dict[str, Any]] = []
    fills = 0
    no_fills = 0
    position_ratio = 0.0
    execution_snapshots: dict[int, tuple[float, int]] = {}
    current_trading_day = None
    daily_realized_pnl = 0.0
    risk_rejections = 0

    def ratio_provider(_at):
        return position_ratio

    decisions = iter_historical_decisions(
        bars, stock_1m=stock_1m, market_5m=market_5m,
        market_15m=market_15m, previous_day=previous_day,
        position_ratio=ratio_provider, strategy_config=strategy_config,
        step_minutes=step_minutes,
    )
    for decision in decisions:
        runtime = decision.get("runtime") or {}
        decision_at = pd.Timestamp(runtime.get("decision_at"))
        signal_at = pd.Timestamp(runtime.get("signal_bar_at")) if runtime.get("signal_bar_at") else None
        if signal_at is None or pd.isna(signal_at):
            prior_signal_bars = bars[bars["datetime"] < decision_at]
            if prior_signal_bars.empty:
                no_fills += int(decision.get("action") in ("BUY", "SELL"))
                continue
            signal_at = pd.Timestamp(prior_signal_bars.iloc[-1]["datetime"])
        candidates = bars.index[bars["datetime"] >= decision_at].tolist()
        if not candidates:
            no_fills += int(decision.get("action") in ("BUY", "SELL"))
            continue
        action = str(decision.get("action") or "")
        if action not in ("BUY", "SELL"):
            continue
        trading_day = pd.Timestamp(signal_at).date()
        if current_trading_day != trading_day:
            current_trading_day = trading_day
            daily_realized_pnl = 0.0
        prior_signal_bars = bars[bars["datetime"] <= signal_at]
        if prior_signal_bars.empty:
            prior_signal_bars = bars[bars["datetime"] < decision_at]
        if prior_signal_bars.empty:
            continue
        mark_price = float(prior_signal_bars.iloc[-1]["close"])
        position_ratio = (
            min(1.0, quantity / max_position_quantity)
            if max_position_quantity else
            quantity * mark_price / max(cash + quantity * mark_price, 1e-9)
        )
        signal_records.append({
            "action": action, "signal_at": str(signal_at),
            "decision_at": str(decision_at), "stage": decision.get("stage"),
            "reason": str(decision.get("reason") or ""),
            "evidence": decision.get("evidence") or {},
        })
        if action == "BUY":
            daily_loss_ratio = min(0.0, daily_realized_pnl) / float(initial_cash)
            if daily_loss_ratio <= -float(max_daily_loss_ratio):
                risk_rejections += 1
                signal_records[-1]["risk_rejection"] = "当日已实现亏损触发日亏损保护"
                continue
            target_ratio = target_position_ratio(decision, position_ratio)
            if target_ratio <= position_ratio:
                continue
            mark = float(bars.iloc[candidates[0]]["open"])
            equity_now = cash + quantity * mark
            if max_position_quantity is None:
                desired_quantity = int(
                    equity_now * target_ratio / (mark * (1 + commission)) // lot_size
                ) * lot_size
            else:
                desired_quantity = int(
                    max_position_quantity * target_ratio // lot_size
                ) * lot_size
            max_single_quantity = int(
                equity_now * max_single_position_ratio / mark // lot_size
            ) * lot_size
            max_total_quantity = int(
                (quantity + max(0.0, equity_now * max_total_exposure - quantity * mark) / mark)
                // lot_size
            ) * lot_size
            max_risk_quantity = int(
                equity_now * max_trade_risk_ratio / (mark * stop_loss) // lot_size
            ) * lot_size
            cash_capacity = int(
                cash / (mark * (1 + slippage) * (1 + commission)) // lot_size
            ) * lot_size
            target_quantity = min(
                desired_quantity, max_single_quantity, max_total_quantity,
                max_risk_quantity, cash_capacity,
            )
            remaining_order = max(0, target_quantity - quantity)
            if remaining_order < lot_size:
                risk_rejections += 1
                signal_records[-1]["risk_rejection"] = "单券仓位、总仓位、现金或单笔2%风险预算限制"
                signal_records[-1]["risk_limits"] = {
                    "desired_quantity": desired_quantity,
                    "max_single_quantity": max_single_quantity,
                    "max_total_quantity": max_total_quantity,
                    "max_risk_quantity": max_risk_quantity,
                    "cash_capacity": cash_capacity,
                }
                continue
        else:
            remaining_order = quantity
        if remaining_order < lot_size:
            continue

        any_fill = False
        expiry_at = signal_at + pd.Timedelta(minutes=order_valid_minutes)
        for bar_index in candidates:
            row = bars.iloc[bar_index]
            bar_at = pd.Timestamp(row["datetime"])
            if bar_at > expiry_at or remaining_order < lot_size:
                break
            # Historical playback knows this Bar only after its end; fill price remains its open.
            bar_completed_at = bar_at + pd.Timedelta(minutes=1)
            causal = validate_next_completed_bar(
                bar_at, signal_at, bar_completed_at, period_minutes=1)
            if not causal["eligible"]:
                no_fills += 1
                continue
            previous_close = previous_close_for(bar_at)
            price_check = validate_bond_price_band(
                row, bar_at, previous_close, listing_date, bond_status)
            if not price_check["eligible"]:
                no_fills += 1
                continue
            fill = calculate_bar_fill(
                row, remaining_order, side=action,
                max_participation=max_participation,
                commission=commission, min_commission=min_commission,
                slippage=slippage, lot_size=lot_size, expected_period="1",
            )
            if not fill["eligible"]:
                no_fills += 1
                continue
            fill_quantity = int(fill["quantity"])
            fill_price = float(fill["price"])
            fee = float(fill["fee"])
            if action == "BUY":
                gross = fill_quantity * fill_price
                if gross + fee > cash:
                    no_fills += 1
                    continue
                cash -= gross + fee
                old_quantity = quantity
                quantity += fill_quantity
                average_cost = (
                    average_cost * old_quantity + fill_price * fill_quantity
                ) / quantity
                entry_fee_total += fee
                cycle_entry_fee += fee
                cycle_entry_quantity += fill_quantity
                if entry_at is None:
                    entry_at = str(bar_at)
                    entry_reason = str(decision.get("reason") or "")
            else:
                if fill_quantity > quantity:
                    fill_quantity = quantity // lot_size * lot_size
                if fill_quantity < lot_size:
                    no_fills += 1
                    continue
                allocated_entry_fee = entry_fee_total * fill_quantity / quantity
                pnl = (fill_price - average_cost) * fill_quantity - allocated_entry_fee - fee
                cash += fill_price * fill_quantity - fee
                quantity -= fill_quantity
                entry_fee_total -= allocated_entry_fee
                cycle_realized_pnl += pnl
                daily_realized_pnl += pnl
                cycle_exit_fee += fee
                cycle_exit_value += fill_price * fill_quantity
                cycle_exit_quantity += fill_quantity
                if quantity == 0:
                    trades.append({
                        "entry_time": str(entry_at), "exit_time": str(bar_at),
                        "entry_cost": round(average_cost, 6),
                        "exit_price": round(cycle_exit_value / max(cycle_exit_quantity, 1), 6),
                        "quantity": cycle_entry_quantity,
                        "pnl": round(cycle_realized_pnl, 2),
                        "return": round(cycle_realized_pnl /
                                        max(average_cost * cycle_entry_quantity, 1e-9), 6),
                        "entry_reason": entry_reason,
                        "exit_reason": str(decision.get("reason") or ""),
                        "entry_fee": round(cycle_entry_fee, 4),
                        "exit_fee": round(cycle_exit_fee, 4),
                    })
                    average_cost = 0.0
                    entry_fee_total = 0.0
                    entry_at = None
                    entry_reason = ""
                    cycle_entry_quantity = 0
                    cycle_entry_fee = 0.0
                    cycle_realized_pnl = 0.0
                    cycle_exit_fee = 0.0
                    cycle_exit_value = 0.0
                    cycle_exit_quantity = 0
            fill_records.append({
                "side": action, "signal_at": str(signal_at),
                "bar_at": str(bar_at), "reference_price": float(fill["reference_price"]),
                "effective_price": fill_price, "quantity": fill_quantity,
                "fee": fee, "slippage": slippage,
                "reason": str(decision.get("reason") or ""),
            })
            remaining_order -= fill_quantity
            fills += 1
            any_fill = True
            execution_snapshots[bar_index] = (cash, quantity)
        if not any_fill:
            no_fills += 1
        if max_position_quantity:
            position_ratio = min(1.0, quantity / max_position_quantity)
        else:
            mark_price = float(bars.iloc[candidates[0]]["close"])
            position_ratio = quantity * mark_price / max(cash + quantity * mark_price, 1e-9)

    mark_cash, mark_quantity = float(initial_cash), 0
    for bar_index, row in enumerate(bars.itertuples(index=False)):
        if bar_index in execution_snapshots:
            mark_cash, mark_quantity = execution_snapshots[bar_index]
        equity_rows.append({
            "datetime": str(row.datetime),
            "equity": mark_cash + mark_quantity * float(row.close),
        })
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
            "closed_trades": len(trades),
            "win_rate": round(wins / len(trades), 6) if trades else 0.0,
            "profit_factor": round(gross_profit / gross_loss, 6) if gross_loss else None,
            "max_drawdown": round(float(drawdown.min()), 6),
            "fills": fills, "no_fills": no_fills,
            "risk_rejections": risk_rejections,
            "open_quantity": quantity,
        },
        "trades": trades,
        "signal_records": signal_records,
        "fill_records": fill_records,
        "equity": equity.to_dict("records"),        "data_range": [str(bars.datetime.iloc[0]), str(bars.datetime.iloc[-1])],
        "bars": len(bars),
        "execution_model": {
            "signal": "completed_bar_close",
            "fill": "next_executable_1m_open",
            "max_participation": max_participation,
            "order_valid_minutes": order_valid_minutes,
            "commission": commission, "minimum_commission": min_commission,
            "slippage": slippage, "lot_size": lot_size,
            "execution_primitives": "paper_execution.shared_v1",
            "strategy_runtime": "paper_strategy_runtime",
            "requires_trusted_volume_metadata": True,
            "requires_active_listing_and_daily_close": True,
            "stop_loss_pct": stop_loss,
            "max_single_position_ratio": max_single_position_ratio,
            "max_total_exposure": max_total_exposure,
            "max_daily_loss_ratio": max_daily_loss_ratio,
            "max_trade_risk_ratio": max_trade_risk_ratio,
        },
    }
