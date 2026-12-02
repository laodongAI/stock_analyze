# -*- coding: utf-8 -*-
"""盘中可转债行为模式与分批操盘规则（研究/模拟专用）。

所有输入必须是已完成K线；本模块不下单、不读取未来Bar。
15分钟用于结构与KDJ择时，5分钟用于成交确认，正股用于联动确认。
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any

import numpy as np
import pandas as pd

from .indicators import kdj, macd


RULE_VERSION = "intraday_v1"


@dataclass
class Decision:
    action: str
    stage: str
    score: float
    reason: str
    occurred_at: str | None
    evidence: dict[str, Any]


def _prepare(frame: pd.DataFrame | None) -> pd.DataFrame:
    if frame is None or frame.empty:
        return pd.DataFrame()
    out = frame.copy()
    if "datetime" not in out and "date" in out:
        out = out.rename(columns={"date": "datetime"})
    required = {"datetime", "open", "high", "low", "close", "volume"}
    if not required.issubset(out.columns):
        return pd.DataFrame()
    out["datetime"] = pd.to_datetime(out["datetime"], errors="coerce")
    for col in ("open", "high", "low", "close", "volume"):
        out[col] = pd.to_numeric(out[col], errors="coerce")
    return (out.dropna(subset=list(required))
            .sort_values("datetime").drop_duplicates("datetime")
            .reset_index(drop=True))


def _indicators(frame: pd.DataFrame) -> pd.DataFrame:
    out = _prepare(frame)
    if len(out) < 35:
        return pd.DataFrame()
    k = kdj(out)
    m = macd(out["close"])
    out["k"] = pd.to_numeric(k["k"], errors="coerce")
    out["d"] = pd.to_numeric(k["d"], errors="coerce")
    out["j"] = pd.to_numeric(k["j"], errors="coerce")
    out["dif"] = pd.to_numeric(m["dif"], errors="coerce")
    out["dea"] = pd.to_numeric(m["dea"], errors="coerce")
    out["hist"] = pd.to_numeric(m["hist"], errors="coerce")
    out["ma5"] = out["close"].rolling(5, min_periods=5).mean()
    out["ma20"] = out["close"].rolling(20, min_periods=20).mean()
    out["volume_base"] = out["volume"].shift(1).rolling(20, min_periods=8).median()
    out["volume_ratio"] = out["volume"] / out["volume_base"].replace(0, np.nan)
    return out


def _near_15m_node(ts: pd.Timestamp, tolerance_minutes: int = 5) -> bool:
    minute = ts.hour * 60 + ts.minute
    # A-share continuous sessions: 09:30-11:30 and 13:00-15:00.
    if not ((570 <= minute <= 690) or (780 <= minute <= 900)):
        return False
    return min(minute % 15, 15 - minute % 15) <= tolerance_minutes


def _stock_strength(stock: pd.DataFrame | None) -> tuple[bool | None, float | None]:
    s = _prepare(stock)
    if len(s) < 4:
        return None, None
    change = float(s.close.iloc[-1] / s.close.iloc[-4] - 1)
    return change > 0, change


def evaluate_intraday(bond_15m: pd.DataFrame, bond_5m: pd.DataFrame,
                      stock_5m: pd.DataFrame | None = None,
                      previous_day: pd.DataFrame | None = None,
                      market_5m: pd.DataFrame | None = None,
                      position_ratio: float = 0.0) -> dict[str, Any]:
    """返回解释型动作建议。动作只表示模拟引擎可消费的意图，不直接成交。"""
    b15, b5 = _indicators(bond_15m), _indicators(bond_5m)
    if b15.empty or b5.empty:
        return asdict(Decision("HOLD", "data_blocked", 0, "15分钟或5分钟已完成K线不足，禁止生成交易信号", None, {}))
    a, z = b15.iloc[-1], b5.iloc[-1]
    ts = pd.Timestamp(a.datetime)
    stock_up, stock_ret = _stock_strength(stock_5m)
    market = _prepare(market_5m)
    prev = _prepare(previous_day)

    kdj_bottom = float(a.j) <= 25 and float(a.j) >= float(b15.j.iloc[-2])
    kdj_turn_up = float(a.k) > float(a.d) and float(b15.k.iloc[-2]) <= float(b15.d.iloc[-2])
    kdj_near_bottom = float(a.j) <= 35 and float(a.j) >= float(b15.j.iloc[-2]) - 2
    at_node = _near_15m_node(ts)
    volume_ratio = float(a.volume_ratio) if pd.notna(a.volume_ratio) else 0.0
    rebound_up = float(a.close) > float(a.open) and float(a.close) > float(b15.close.iloc[-2])
    volume_confirmed = volume_ratio >= 1.25
    above_ma = bool(a.close >= a.ma20) if pd.notna(a.ma20) else False
    five_green = bool(z.hist < 0 and z.hist < b5.hist.iloc[-2])
    break_prev_low = bool(z.close < b5.low.iloc[-2])
    kdj_top_turn = bool(a.j >= 80 and a.j < b15.j.iloc[-2])
    sell_confirmed = kdj_top_turn and five_green and break_prev_low

    # Behavioral clues: observations, not standalone guaranteed entry signals.
    market_falling = False
    if len(market) >= 2:
        market_falling = float(market.close.iloc[-1]) < float(market.close.iloc[-2])
    previous_time_similarity = False
    if len(prev) >= 8:
        prior = prev.tail(8)
        today = b15.tail(8)
        if len(today) == len(prior):
            prior_ret = float(prior.close.iloc[-1] / prior.close.iloc[0] - 1)
            today_ret = float(today.close.iloc[-1] / today.close.iloc[0] - 1)
            previous_time_similarity = abs(prior_ret - today_ret) <= 0.008

    pattern_flags = {
        "ma_hold_breakout": above_ma and float(a.close) > float(a.ma5),
        "15m_volume_selloff_watch": float(a.close) < float(a.open) and volume_ratio >= 1.5,
        "market_relative_resilience": market_falling and float(z.close) >= float(b5.low.iloc[-2]),
        "previous_day_time_pattern": previous_time_similarity,
        "morning_high_watch": 630 <= ts.hour * 60 + ts.minute <= 660,
        "afternoon_rebound_watch": ts.hour >= 13 and float(a.close) > float(a.open),
    }

    # Staged entry: first probe at KDJ bottom-near zone around a 15m node;
    # add only after rebound volume, stock confirmation and 5m price confirmation.
    action, stage, score = "HOLD", "observe", 0.0
    reasons = []
    if at_node and kdj_near_bottom:
        action, stage, score = "BUY", "probe_20pct", 0.20
        reasons.append("处于15分钟节点前后5分钟窗口，15分钟KDJ接近底部，允许试探建仓20%")
        if kdj_bottom:
            reasons.append("KDJ低位开始抬头，底部信号增强")
        else:
            reasons.append("KDJ尚未完成低位拐头，当前只允许小仓试探")
        if volume_confirmed and rebound_up:
            score += 0.20
            reasons.append(f"反弹放量确认，成交量为前序基准的{volume_ratio:.2f}倍")
        else:
            reasons.append("反弹放量尚未确认，不允许快速加仓，预期反弹空间按弱势处理")
        if stock_up is True:
            score += 0.20
            reasons.append(f"正股同步偏强，近3根5分钟涨幅{(stock_ret or 0)*100:.2f}%")
        elif stock_up is False:
            reasons.append("正股偏弱，禁止追加仓位")
        if above_ma:
            score += 0.10
            reasons.append("转债运行在20均线上方")
        if kdj_turn_up and volume_confirmed and rebound_up and stock_up is not False:
            stage, score = "add_30pct", max(score, 0.50)
            reasons.append("KDJ拐头、放量反弹与正股确认同时成立，可追加30%")
        if score >= 0.60 and position_ratio < 0.50:
            stage = "add_50pct"
            score = min(score, 0.70)
            reasons.append("多周期确认较强，允许继续分批加仓，但总仓位仍受账户风控限制")

    if sell_confirmed:
        action, stage, score = "SELL", "exit_confirmed", 1.0
        reasons = [
            "15分钟KDJ高位拐头向下",
            "5分钟MACD绿柱扩大/走弱",
            "最新5分钟收盘跌破前一根5分钟K线最低点",
            "三项卖出条件同时满足，触发模拟减仓/清仓规则",
        ]
    elif kdj_top_turn:
        reasons.append("15分钟KDJ高位拐头，但5分钟绿柱与前低破位尚未同时确认，继续监控")

    evidence = {
        "rule_version": RULE_VERSION,
        "bar_15m_at": str(a.datetime), "bar_5m_at": str(z.datetime),
        "kdj_j_15m": float(a.j), "kdj_turn_up_15m": bool(kdj_turn_up),
        "kdj_top_turn_15m": bool(kdj_top_turn), "near_15m_node": bool(at_node),
        "volume_ratio_15m": volume_ratio, "volume_confirmed": bool(volume_confirmed),
        "rebound_up": bool(rebound_up), "above_ma20": bool(above_ma),
        "stock_return_3x5m": stock_ret, "stock_up": stock_up,
        "macd_hist_5m": float(z.hist), "five_min_green": bool(five_green),
        "break_previous_5m_low": bool(break_prev_low),
        "patterns": pattern_flags,
    }
    return asdict(Decision(action, stage, score, "；".join(reasons) if reasons else "没有满足买卖条件，继续观察", str(ts), evidence))
