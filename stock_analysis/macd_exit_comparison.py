# -*- coding: utf-8 -*-
"""5分钟MACD入场 + 30分钟趋势过滤/分级退出实验。"""
from __future__ import annotations

from typing import Any
import numpy as np
import pandas as pd

from .config import BOND_COST
from .indicators import macd, kdj


VARIANTS = [
    {"key": "pure", "name": "A 纯MACD全出", "description": "5分钟金叉买入，5分钟死叉全部卖出"},
    {"key": "partial", "name": "B 死叉分批退出", "description": "5分钟金叉买入，死叉先卖一半，弱势延续再退出"},
    {"key": "trend", "name": "C 30分钟趋势确认", "description": "5分钟金叉买入，30分钟趋势转弱才确认退出"},
    {"key": "combined", "name": "D 多周期+分批保护", "description": "5分钟MACD/KDJ入场，30分钟过滤，死叉分批并执行2%风险保护"},
]


def _prepare(frame: pd.DataFrame, label: str) -> pd.DataFrame:
    required = {"datetime", "open", "high", "low", "close", "volume"}
    if frame is None or frame.empty or not required.issubset(frame.columns):
        raise ValueError(f"{label}行情为空或缺少OHLCV字段")
    df = frame.copy().reset_index(drop=True)
    df["datetime"] = pd.to_datetime(df["datetime"], errors="coerce")
    for col in ("open", "high", "low", "close", "volume"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["datetime", "open", "high", "low", "close", "volume"])
    df = df.sort_values("datetime").drop_duplicates("datetime").reset_index(drop=True)
    if (df[["open", "high", "low", "close"]] <= 0).any().any() or (df["volume"] < 0).any():
        raise ValueError(f"{label}价格或成交量存在非法值")
    return df


def _cross(close: pd.Series) -> pd.DataFrame:
    m = macd(close.astype(float), 12, 26, 9)
    m["golden"] = (m.dif > m.dea) & (m.dif.shift(1) <= m.dea.shift(1))
    m["death"] = (m.dif < m.dea) & (m.dif.shift(1) >= m.dea.shift(1))
    return m


def _complete_higher_bars(primary: pd.DataFrame, higher: pd.DataFrame, base_bars: int = 6) -> pd.DataFrame:
    """只保留由完整5分钟基础Bar组成的30分钟Bar，避免缺行情造成伪完整趋势。"""
    if primary is None or primary.empty or higher is None or higher.empty:
        return higher.iloc[0:0].copy() if higher is not None else pd.DataFrame()
    dt = pd.to_datetime(primary["datetime"], errors="coerce").dropna()
    bucket = (dt - pd.Timedelta(seconds=1)).dt.floor("30min") + pd.Timedelta(minutes=30)
    counts = bucket.value_counts()
    complete = set(counts[counts >= int(base_bars)].index)
    out = higher.copy()
    out["datetime"] = pd.to_datetime(out["datetime"], errors="coerce")
    return out[out.datetime.isin(complete)].sort_values("datetime").reset_index(drop=True)


def _trend_context(primary: pd.DataFrame, higher: pd.DataFrame) -> pd.DataFrame:
    """30m bar仅在其结束后可见，按可用时间向5m bar close做asof映射。"""
    h = higher.copy()
    hm = _cross(h.close)
    hk = kdj(h, 9)
    # 根因修复：hm 是 indicators.macd 返回的 DataFrame，其 "hist" 列名与 pandas
    # 内置的 DataFrame.hist 绘图方法同名，属性访问 hm.hist 会被方法遮蔽、
    # 返回绑定方法而非列数据，导致 trend_hist 列被静默写入函数对象。
    # 改用方括号取列，彻底避开遮蔽（dif/dea 无同名方法，保持原写法）。
    h["trend_dif"], h["trend_dea"], h["trend_hist"] = hm.dif, hm.dea, hm["hist"]
    h["trend_k"], h["trend_d"] = hk.k, hk.d
    # 项目15/30/60分钟Bar由5分钟Bar重采样，时间戳标记Bar结束时刻；
    # 5分钟信号在当前Bar结束时确认，因此只允许时间戳不晚于该时刻的30分钟Bar参与决策。
    h["available_at"] = h.datetime
    h = h[["available_at", "trend_dif", "trend_dea", "trend_hist", "trend_k", "trend_d"]]
    p = primary[["datetime"]].copy()
    p["decision_at"] = p.datetime
    merged = pd.merge_asof(p.sort_values("decision_at"), h.sort_values("available_at"),
                           left_on="decision_at", right_on="available_at", direction="backward")
    return merged.reset_index(drop=True)


def _sell_at(
    *, df: pd.DataFrame, i: int, qty: int, avg_cost: float, signal_time: str,
    reason: str, future_windows=(3, 6, 12),
) -> dict[str, Any]:
    px = float(df.at[i, "open"]) * (1 - BOND_COST.slippage)
    gross = qty * px
    fee = max(gross * BOND_COST.commission, BOND_COST.min_commission)
    pnl = gross - fee - qty * avg_cost
    future = {}
    for n in future_windows:
        tail = df.iloc[i + 1:i + 1 + n]
        high = float(tail.high.max()) if not tail.empty else None
        low = float(tail.low.min()) if not tail.empty else None
        future[f"future_{n}bar_high"] = high
        future[f"future_{n}bar_low"] = low
        future[f"potential_upside_{n}bar"] = (
            round(max(0.0, high - px) * qty, 2) if high is not None else None
        )
        future[f"potential_drawdown_{n}bar"] = (
            round(max(0.0, px - low) * qty, 2) if low is not None else None
        )
    return {
        "signal_time": signal_time, "fill_time": str(df.at[i, "datetime"]),
        "fill_price": round(px, 4), "quantity": qty, "pnl": round(pnl, 2),
        "return": pnl / (qty * avg_cost) if qty * avg_cost else 0.0,
        "reason": reason, **future,
    }


def _run_one(
    df: pd.DataFrame, context: pd.DataFrame, key: str, *,
    initial_cash: float, position_pct: float, start_at: str | None,
) -> dict[str, Any]:
    m = _cross(df.close)
    k = kdj(df, 9)
    ma20 = df.close.rolling(20, min_periods=20).mean()
    vol_avg = df.volume.rolling(20, min_periods=20).mean().shift(1)
    cash, qty, avg_cost = float(initial_cash), 0, 0.0
    entry_price = 0.0
    highest_close = 0.0
    entry_signal_time = None
    entry_fill_time = None
    pending = None
    exits: list[dict[str, Any]] = []
    equity: list[dict[str, Any]] = []
    skipped = 0
    start = pd.Timestamp(start_at) if start_at else None
    position_start_i = None

    for i in range(len(df)):
        # 所有信号在前一根bar收盘后产生，在本根bar开盘执行。
        if pending and pending["action"] == "buy" and qty == 0:
            px = float(df.at[i, "open"]) * (1 + BOND_COST.slippage)
            budget = cash * position_pct / 100
            lots = int(budget / (px * (1 + BOND_COST.commission)) // BOND_COST.lot_size)
            buy_qty = lots * BOND_COST.lot_size
            if buy_qty > 0:
                gross = buy_qty * px
                fee = max(gross * BOND_COST.commission, BOND_COST.min_commission)
                cash -= gross + fee
                qty, avg_cost, entry_price = buy_qty, (gross + fee) / buy_qty, px
                highest_close = float(df.at[i, "close"])
                entry_signal_time = pending["signal_time"]
                entry_fill_time = str(df.at[i, "datetime"])
                position_start_i = i
        elif pending and pending["action"] in {"sell_half", "sell_all"} and qty > 0:
            sell_qty = qty if pending["action"] == "sell_all" else max(BOND_COST.lot_size, (qty // 2 // BOND_COST.lot_size) * BOND_COST.lot_size)
            sell_qty = min(sell_qty, qty)
            item = _sell_at(df=df, i=i, qty=sell_qty, avg_cost=avg_cost,
                            signal_time=pending["signal_time"], reason=pending["reason"])
            exits.append({**item, "entry_signal_time": entry_signal_time,
                          "entry_time": entry_fill_time, "entry_price": round(entry_price, 4)})
            cash += sell_qty * item["fill_price"] - max(
                sell_qty * item["fill_price"] * BOND_COST.commission, BOND_COST.min_commission
            )
            qty -= sell_qty
            if qty == 0:
                avg_cost = entry_price = highest_close = 0.0
                entry_signal_time = entry_fill_time = None
                position_start_i = None
        pending = None

        t = pd.Timestamp(df.at[i, "datetime"])
        active = start is None or t >= start
        if qty:
            highest_close = max(highest_close, float(df.at[i, "close"]))
        marked = cash + qty * float(df.at[i, "close"])
        if active:
            equity.append({"time": str(t), "equity": round(marked, 2)})
        if i >= len(df) - 1 or not active:
            continue

        if qty == 0:
            if bool(m.golden.iloc[i]):
                if key == "combined":
                    ok = (pd.notna(context.trend_k.iloc[i]) and
                          context.trend_k.iloc[i] > context.trend_d.iloc[i] and
                          k.k.iloc[i] > k.d.iloc[i] and k.k.iloc[i] > k.k.iloc[i-1])
                else:
                    ok = True
                if ok:
                    pending = {"action": "buy", "signal_time": str(t), "reason": "5分钟MACD金叉"}
                else:
                    skipped += 1
        else:
            # 根因修复：m 是含 "hist" 列的 DataFrame，m.hist 被 pandas 内置的
            # DataFrame.hist 绘图方法遮蔽，触发
            # AttributeError: 'function' object has no attribute 'iloc'。
            # 必须用方括号取列 m["hist"]。
            hist_weak = m["hist"].iloc[i] < m["hist"].iloc[i - 1]
            macd_weak = m.dif.iloc[i] < m.dea.iloc[i]
            higher_death = (
                pd.notna(context.trend_dif.iloc[i]) and
                context.trend_dif.iloc[i] < context.trend_dea.iloc[i] and
                context.trend_hist.iloc[i] < 0
            )
            stop_hit = float(df.at[i, "close"]) <= entry_price * 0.98
            trail_hit = float(df.at[i, "close"]) <= highest_close * 0.98
            if stop_hit:
                pending = {"action": "sell_all", "signal_time": str(t),
                           "reason": "统一2%风险保护退出（收盘确认，下一根开盘执行）"}
            elif key == "pure" and bool(m.death.iloc[i]):
                pending = {"action": "sell_all", "signal_time": str(t), "reason": "5分钟MACD死叉全部退出"}
            elif key == "partial":
                if bool(m.death.iloc[i]):
                    pending = {"action": "sell_half", "signal_time": str(t), "reason": "首次5分钟MACD死叉减半"}
                elif macd_weak and hist_weak and (pd.notna(ma20.iloc[i]) and df.close.iloc[i] < ma20.iloc[i]):
                    pending = {"action": "sell_all", "signal_time": str(t), "reason": "死叉后弱势延续并跌破MA20"}
            elif key == "trend":
                if (bool(m.death.iloc[i]) and higher_death) or (higher_death and macd_weak and hist_weak):
                    pending = {"action": "sell_all", "signal_time": str(t), "reason": "30分钟趋势转弱确认退出"}
            elif key == "combined":
                if trail_hit:
                    pending = {"action": "sell_all", "signal_time": str(t),
                               "reason": "2%移动止盈保护退出"}
                elif bool(m.death.iloc[i]):
                    pending = {"action": "sell_half", "signal_time": str(t), "reason": "5分钟死叉先减半"}
                elif higher_death and macd_weak and hist_weak:
                    pending = {"action": "sell_all", "signal_time": str(t), "reason": "30分钟转弱退出剩余仓位"}

    final_equity = cash + qty * float(df.close.iloc[-1])
    peak, max_dd = float(initial_cash), 0.0
    for point in equity:
        peak = max(peak, float(point["equity"]))
        if peak > 0:
            max_dd = min(max_dd, float(point["equity"]) / peak - 1)
    realized = sum(x["pnl"] for x in exits)
    wins = sum(x["pnl"] > 0 for x in exits)
    loss_sum = abs(sum(x["pnl"] for x in exits if x["pnl"] < 0))
    profit_sum = sum(x["pnl"] for x in exits if x["pnl"] > 0)
    upside = {str(n): round(sum(x[f"potential_upside_{n}bar"] or 0 for x in exits), 2)
              for n in (3, 6, 12)}
    adverse = {str(n): round(sum(x[f"potential_drawdown_{n}bar"] or 0 for x in exits), 2)
               for n in (3, 6, 12)}
    return {
        "variant": key, "variant_name": next(x["name"] for x in VARIANTS if x["key"] == key),
        "description": next(x["description"] for x in VARIANTS if x["key"] == key),
        "final_equity": round(final_equity, 2), "total_return": final_equity / initial_cash - 1,
        "realized_pnl": round(realized, 2),
        "unrealized_pnl": round(qty * float(df.close.iloc[-1]) - qty * avg_cost, 2) if qty else 0.0,
        "max_drawdown": max_dd, "exit_fills": len(exits),
        "win_rate": wins / len(exits) if exits else 0.0,
        "profit_factor": profit_sum / loss_sum if loss_sum else None,
        "skipped_entries": skipped, "open_position": {"quantity": qty, "entry_time": entry_fill_time},
        "potential_upside_after_exit": upside, "potential_drawdown_after_exit": adverse,
        "exit_details": exits,
        "equity_curve": equity,
    }


def run_exit_comparison(
    primary_frame: pd.DataFrame, higher_frame: pd.DataFrame, *, code: str, name: str = "",
    initial_cash: float = 100000, position_pct: float = 100, start_at: str | None = None,
) -> dict[str, Any]:
    if not 0 < position_pct <= 100 or not np.isfinite(initial_cash) or initial_cash <= 0:
        raise ValueError("资金或仓位参数无效")
    df = _prepare(primary_frame, "5分钟")
    higher = _prepare(higher_frame, "30分钟")
    context = _trend_context(df, higher)
    if len(higher) < 40 or context.trend_dif.notna().sum() < 5:
        raise ValueError("30分钟历史数据不足：至少需要40根Bar完成MACD预热和趋势确认")
    results = [_run_one(df, context, v["key"], initial_cash=initial_cash,
                        position_pct=position_pct, start_at=start_at) for v in VARIANTS]
    evaluated = df if not start_at else df[df.datetime >= pd.Timestamp(start_at)]
    if evaluated.empty:
        raise ValueError("指定开始日期之后没有5分钟K线")
    return {
        "ok": True, "code": str(code), "name": str(name), "period": "5",
        "higher_period": "30", "bars": int(len(evaluated)),
        "warmup_bars": int(len(df) - len(evaluated)),
        "data_start": str(evaluated.iloc[0].datetime), "data_end": str(evaluated.iloc[-1].datetime),
        "execution": {"signal": "5m_bar_close", "fill": "next_5m_bar_open",
                      "higher_timeframe_available_after_close": True,
                      "slippage": BOND_COST.slippage, "commission": BOND_COST.commission,
                      "min_commission": BOND_COST.min_commission, "lot_size": BOND_COST.lot_size,
                      "max_loss_guard": 0.02,
                      "risk_guard_applies_to_all_variants": True,
                      "risk_guard_fill": "next_bar_open_not_guaranteed_at_2pct"},
        "results": results,
        "interpretation": {
            "potential_upside_after_exit": "卖出后未来3/6/12根5分钟Bar最高价与卖出价的差额乘以卖出张数，仅作事后卖飞归因，不计入策略收益",
            "higher_timeframe_alignment": "30分钟Bar的结束时间不晚于5分钟决策时间才可参与决策，未完成Bar不可见",
            "potential_drawdown_after_exit": "卖出后未来3/6/12根5分钟Bar最低价相对卖出价的最大不利波动乘以卖出张数，仅作事后归因，不计入策略收益",
        },
    }
