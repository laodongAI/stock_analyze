# -*- coding: utf-8 -*-
"""可转债 DIF/DEA 金叉死叉独立回测。

信号在当前 bar 收盘确认，下一根 bar 开盘成交；T+0、10张一手；
只使用已收盘 bar，不使用未来数据。该模块不触发行情网络请求。
"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from .config import BOND_COST
from .indicators import macd


VARIANTS = (
    {"key": "pure", "name": "纯MACD", "volume_filter": False, "trend_filter": False},
    {"key": "volume", "name": "MACD+成交量", "volume_filter": True, "trend_filter": False},
    {"key": "trend", "name": "MACD+趋势", "volume_filter": False, "trend_filter": True},
)


def _crosses(close: pd.Series, fast: int, slow: int, signal: int) -> pd.DataFrame:
    values = macd(close.astype(float), fast=fast, slow=slow, signal=signal)
    prev_dif, prev_dea = values["dif"].shift(1), values["dea"].shift(1)
    values["golden"] = (values["dif"] > values["dea"]) & (prev_dif <= prev_dea)
    values["death"] = (values["dif"] < values["dea"]) & (prev_dif >= prev_dea)
    return values


def run_variant(
    frame: pd.DataFrame,
    *,
    variant: dict[str, Any],
    initial_cash: float = 100_000,
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
    position_pct: float = 100,
    start_at: str | None = None,
) -> dict[str, Any]:
    required = {"datetime", "open", "high", "low", "close", "volume"}
    if not required.issubset(frame.columns):
        raise ValueError("分钟线缺少必要字段")
    df = frame.copy().reset_index(drop=True)
    df["datetime"] = pd.to_datetime(df["datetime"], errors="coerce")
    for col in ("open", "high", "low", "close", "volume"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["datetime", "open", "close", "volume"]).reset_index(drop=True)
    if len(df) < max(slow + signal + 2, 40):
        raise ValueError(f"有效K线不足，至少需要{max(slow + signal + 2, 40)}根")
    if (df[["open", "close"]] <= 0).any().any() or (df["volume"] < 0).any():
        raise ValueError("K线价格或成交量存在非法值")
    if not 0 < float(position_pct) <= 100:
        raise ValueError("单次仓位比例必须在0到100%之间")
    if not np.isfinite(float(initial_cash)) or float(initial_cash) <= 0:
        raise ValueError("初始资金必须为正数")

    ind = _crosses(df["close"], fast, slow, signal)
    vol_avg = df["volume"].rolling(20, min_periods=20).mean().shift(1)
    ma20 = df["close"].rolling(20, min_periods=20).mean()
    cash, qty, entry_cost = float(initial_cash), 0, 0.0
    entry = None
    trades: list[dict[str, Any]] = []
    equity: list[dict[str, Any]] = []
    pending: str | None = None
    pending_signal_at: str | None = None
    skipped_entries = 0
    trade_start = pd.Timestamp(start_at) if start_at else None

    def buy_fill(i: int) -> None:
        nonlocal cash, qty, entry_cost, entry
        px = float(df.at[i, "open"]) * (1 + BOND_COST.slippage)
        budget = cash * float(position_pct) / 100
        lots = int(budget / (px * (1 + BOND_COST.commission)) // BOND_COST.lot_size)
        if lots <= 0:
            return
        qty = lots * BOND_COST.lot_size
        gross = qty * px
        fee = max(gross * BOND_COST.commission, BOND_COST.min_commission)
        cash -= gross + fee
        entry_cost = gross + fee
        entry = {"time": str(df.at[i, "datetime"]), "price": px,
                 "signal_time": pending_signal_at, "quantity": qty}

    def sell_fill(i: int) -> None:
        nonlocal cash, qty, entry_cost, entry
        px = float(df.at[i, "open"]) * (1 - BOND_COST.slippage)
        gross = qty * px
        fee = max(gross * BOND_COST.commission, BOND_COST.min_commission)
        pnl = gross - fee - entry_cost
        trades.append({
            "entry_time": entry["time"], "entry_signal_time": entry["signal_time"],
            "exit_signal_time": pending_signal_at, "exit_time": str(df.at[i, "datetime"]),
            "entry_price": round(entry["price"], 4), "exit_price": round(px, 4),
            "quantity": qty, "pnl": round(pnl, 2),
            "return": pnl / entry_cost if entry_cost else 0.0,
            "holding_bars": i - entry["bar_index"],
        })
        cash += gross - fee
        qty, entry_cost, entry = 0, 0.0, None

    for i in range(len(df)):
        if pending == "buy" and qty == 0:
            buy_fill(i)
            if entry is not None:
                entry["bar_index"] = i
        elif pending == "sell" and qty > 0:
            sell_fill(i)
        pending = None
        pending_signal_at = None

        current_time = pd.Timestamp(df.at[i, "datetime"])
        active_window = trade_start is None or current_time >= trade_start
        mark_equity = cash + qty * float(df.at[i, "close"])
        if active_window:
            equity.append({"time": str(df.at[i, "datetime"]), "equity": round(mark_equity, 2)})

        # 最后一根没有下一根开盘价，禁止在同一根收盘价假成交。
        if i >= len(df) - 1 or not active_window:
            continue
        if qty == 0:
            if bool(ind.at[i, "golden"]):
                volume_ok = (not variant["volume_filter"] or
                             (pd.notna(vol_avg.iloc[i]) and df.at[i, "volume"] >= vol_avg.iloc[i]))
                trend_ok = (not variant["trend_filter"] or
                            (pd.notna(ma20.iloc[i]) and df.at[i, "close"] > ma20.iloc[i]))
                if volume_ok and trend_ok:
                    pending, pending_signal_at = "buy", str(df.at[i, "datetime"])
                else:
                    skipped_entries += 1
        elif bool(ind.at[i, "death"]):
            pending, pending_signal_at = "sell", str(df.at[i, "datetime"])

    # 区间末尾仍持仓：按最后收盘价估值，作为未实现盈亏，不伪造卖出成交。
    final_equity = cash + qty * float(df.iloc[-1]["close"])
    peak = float(initial_cash)
    max_dd = 0.0
    for point in equity:
        peak = max(peak, float(point["equity"]))
        if peak > 0:
            max_dd = min(max_dd, float(point["equity"]) / peak - 1)
    if qty:
        unrealized = qty * float(df.iloc[-1]["close"]) - entry_cost
    else:
        unrealized = 0.0
    realized = sum(float(t["pnl"]) for t in trades)
    wins = sum(1 for t in trades if t["pnl"] > 0)
    losses = [float(t["pnl"]) for t in trades if t["pnl"] < 0]
    return {
        "variant": variant["key"], "variant_name": variant["name"],
        "initial_cash": round(float(initial_cash), 2), "final_equity": round(final_equity, 2),
        "total_return": final_equity / float(initial_cash) - 1,
        "realized_pnl": round(realized, 2), "unrealized_pnl": round(unrealized, 2),
        "max_drawdown": max_dd, "trades": len(trades),
        "win_rate": wins / len(trades) if trades else 0.0,
        "avg_trade_return": float(np.mean([t["return"] for t in trades])) if trades else 0.0,
        "profit_factor": (sum(t["pnl"] for t in trades if t["pnl"] > 0) / abs(sum(losses))
                          if losses else None),
        "skipped_entries": skipped_entries, "open_position": {
            "quantity": qty, "entry_time": entry["time"] if entry else None,
            "entry_price": entry["price"] if entry else None,
        },
        "trades_detail": trades, "equity_curve": equity,
    }


def run_macd_crossover(
    frame: pd.DataFrame,
    *,
    code: str,
    name: str = "",
    period: str = "5",
    initial_cash: float = 100_000,
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
    position_pct: float = 100,
    start_at: str | None = None,
) -> dict[str, Any]:
    if fast < 2 or slow <= fast or signal < 2:
        raise ValueError("MACD参数必须满足 fast>=2、slow>fast、signal>=2")
    results = [run_variant(frame, variant=v, initial_cash=initial_cash, fast=fast,
                           slow=slow, signal=signal, position_pct=position_pct,
                           start_at=start_at)
               for v in VARIANTS]
    evaluation = frame.copy()
    evaluation["datetime"] = pd.to_datetime(evaluation["datetime"], errors="coerce")
    if start_at:
        evaluation = evaluation[evaluation["datetime"] >= pd.Timestamp(start_at)]
    if evaluation.empty:
        raise ValueError("指定开始日期之后没有可回测K线")
    return {
        "ok": True, "code": str(code), "name": str(name), "period": str(period),
        "bars": int(len(evaluation)), "warmup_bars": int(len(frame) - len(evaluation)),
        "data_start": str(evaluation.iloc[0]["datetime"]),
        "data_end": str(evaluation.iloc[-1]["datetime"]),
        "parameters": {"fast": fast, "slow": slow, "signal": signal,
                       "position_pct": position_pct},
        "execution": {"signal": "bar_close", "fill": "next_bar_open",
                      "slippage": BOND_COST.slippage, "commission": BOND_COST.commission,
                      "min_commission": BOND_COST.min_commission, "lot_size": BOND_COST.lot_size,
                      "stamp_tax_sell": BOND_COST.stamp_tax_sell,
                      "open_position_marked_to_market": True},
        "results": results,
    }
