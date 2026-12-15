# -*- coding: utf-8 -*-
"""策略集复盘归因：为什么亏损 / 应买未买 / 应卖未卖（纯计算，不落库）。

输入是一次回放的结果（回合、事件、监控池）与回放数据集（决策帧），输出可 JSON 化的复盘报告
与可在K线上标点的坐标。"应买/应卖"是事后视角（会用到之后的Bar），只用于复盘和调参依据，
绝不进入实时决策——实时决策仍然只看 rule_signals 里 dt<=t 的特征。
"""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

import numpy as np
import pandas as pd

from domains.strategy import legacy_strategy_set_rules as rules
from application.services.legacy_strategy_set_engine import CodeData
from domains.strategy.legacy_strategy_set import StrategySet
from application.serialization import clean_json

SWING_PCT = 0.008        # 事后波段最小涨幅：某根5分钟收盘 → 其后1小时内最高收盘
HORIZON_BARS = 12        # 事后观察窗口（5分钟Bar数），60分钟
SELL_GAP_PCT = 0.005     # 应卖未卖：持有期最高点收益比实际收益至少高出这么多
NEAR_PCT = SELL_GAP_PCT  # 顶部区域：最高点之后回落未超过这个幅度的Bar（与上面的差距口径一致）
NEAR_BARS = 6            # 顶部区域最多看到最高点后第几根
MAX_ITEMS = 60           # 各类明细保留条数
MAX_MARKS = 1500         # K线标点上限
_FMT = "%Y-%m-%d %H:%M:%S"

LOSS_CAUSES: dict[str, str] = {
    "index_green": "持有期创业板指转入绿区",
    "force_exit": "尾盘强平出局",
    "kdj_not_bottom": "KDJ未真正见底即入场",
    "fake_breakout": "假突破（跌回突破位下方）",
    "support_failed": "抗跌失败（跌破前一根15分钟低点）",
    "no_volume": "无放量反弹",
    "stock_weak": "正股走弱",
    "missed_sell": "应卖未卖（曾有浮盈未落袋）",
    "no_rebound": "入场后无反弹·直接止损",
    "range_exit": "持有到期·震荡出局",
    "other": "其他",
}
BLOCK_LABELS: dict[str, str] = {
    "gate": "创业板指门禁未放行",
    "time": "不在允许建仓时段",
    "cooldown": "刚卖出·冷却期内",
    "rounds": "已达单日回合上限",
    "risk": "风控拒绝（仓位/亏损上限/资金不足）",
    "unknown": "规则已触发但未成交（委托到期或其它限制）",
}
EXIT_LABELS: dict[str, str] = {
    "stop_loss": "止损", "take_profit": "止盈", "force_exit": "尾盘强平", "rule_sell": "规则卖点",
    "index_green": "指数转绿离场", "habit_late": "习惯·尾盘杀跌提前离场", "habit_morning": "习惯·高点时段落袋",
    "max_hold": "最长持有到期", "other": "其他",
}
# 条件错失时取哪些特征留档，供调参时看"差多少"（中位数）
_KEY_VALUES: dict[str, tuple[str, ...]] = {
    "vol_ok": ("c15_vr", "vr5"), "momentum_up": ("vr5",), "breakout15": ("c15_vr", "c15_breakout_high"),
    "kdj_near_bottom": ("j15l", "k15l"), "stock_strong": ("stk_day_ret", "stk_ret3"),
    "above_ma": ("c15_ma20",), "recent_panic": ("c15_ret", "c15_vr"), "rs_setup": ("idx_day_ret", "day_ret"),
    "in_window": ("phase",), "time_ok": ("mod",), "gate_ok": ("idx_vr15",),
    "sync_trigger": ("idx_vr15",), "habit_window": ("pd_low_mod",),
}


def exit_kind(trade: dict[str, Any]) -> str:
    """回合的离场类型：优先取引擎记录的 exit_kind，旧记录按原因文本回推。"""
    kind = str(trade.get("exit_kind") or "")
    if kind:
        return kind
    reason = str(trade.get("exit_reason") or "")
    for prefix, key in (("止损", "stop_loss"), ("止盈", "take_profit"), ("尾盘强平", "force_exit"),
                        ("已达最长持有", "max_hold"), ("前一日尾盘杀跌", "habit_late"),
                        ("前一日高点", "habit_morning")):
        if reason.startswith(prefix):
            return key
    if "三条件同时成立" in reason:
        return "rule_sell"
    if "创业板指15分钟MACD转入绿区" in reason:
        return "index_green"
    return "other"


def _value(frame: pd.DataFrame, i: int, column: str) -> float:
    try:
        number = float(frame.at[i, column])
    except (TypeError, ValueError, KeyError):
        return np.nan
    return number if np.isfinite(number) else np.nan


def _text(frame: pd.DataFrame, i: int, column: str) -> str:
    value = frame.at[i, column]
    if value is None or (isinstance(value, float) and not np.isfinite(value)):
        return ""
    return str(value)


def _stamp(frame: pd.DataFrame, i: int) -> str:
    return pd.Timestamp(frame.at[i, "dt"]).strftime(_FMT)


def _hold_indices(frame: pd.DataFrame, entry_at: str, exit_at: str) -> np.ndarray:
    """持有期内可做卖出决策的行：首笔成交之后、离场成交Bar开始之前的全部决策点。"""
    dt = frame["dt"].to_numpy()
    start = pd.Timestamp(entry_at).to_datetime64()
    end = (pd.Timestamp(exit_at) - pd.Timedelta(minutes=rules.BAR_MINUTES)).to_datetime64()
    idx = np.flatnonzero((dt >= start) & (dt <= end))
    if len(idx):
        return idx
    return np.array([max(0, int(np.searchsorted(dt, start)) - 1)])


def _entry_index(data: CodeData, trade: dict[str, Any]) -> int | None:
    """首笔建仓对应的决策行：优先用成交阶段记录的信号时刻，旧记录回退到成交Bar的前一根。"""
    stages = trade.get("stages") or []
    stamp = stages[0].get("signal_at") if stages else None
    if not stamp:
        stamp = (pd.Timestamp(trade["entry_at"]) - pd.Timedelta(minutes=rules.BAR_MINUTES)).strftime(_FMT)
    return data.row_at(pd.Timestamp(stamp))


def _values_at(frame: pd.DataFrame, i: int, columns: tuple[str, ...]) -> dict[str, Any]:
    return {c: (_text(frame, i, c) if c == "phase" else _value(frame, i, c)) for c in columns}


def _median(values: list[Any]) -> float | None:
    arr = np.array([v for v in values if v is not None and np.isfinite(v)], dtype=float)
    return round(float(np.median(arr)), 4) if len(arr) else None


def _column_stats(samples: list[dict[str, Any]]) -> dict[str, Any]:
    """一组样本的逐列统计：数值列取中位数，文本列取分布。"""
    out: dict[str, Any] = {}
    for column in (samples[0] if samples else {}):
        column_values = [s[column] for s in samples if column in s]
        if column == "phase":
            out["phase_dist"] = dict(Counter(str(v) for v in column_values))
        else:
            median = _median(column_values)
            if median is not None:
                out[column] = median
    return out


def _mean(values: list[float]) -> float:
    return round(float(np.mean(values)), 6) if values else 0.0


def summarize_exits(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按离场类型汇总：笔数/胜率/盈亏。"""
    rows: dict[str, dict[str, Any]] = {}
    for trade in trades:
        kind = exit_kind(trade)
        row = rows.setdefault(kind, {"kind": kind, "label": EXIT_LABELS.get(kind, kind), "trades": 0,
                                     "wins": 0, "pnl": 0.0, "ret": 0.0})
        pnl = float(trade.get("pnl") or 0.0)
        row["trades"] += 1
        row["wins"] += int(pnl > 0)
        row["pnl"] += pnl
        row["ret"] += float(trade.get("ret") or 0.0)
    out = sorted(rows.values(), key=lambda r: -r["trades"])
    for row in out:
        row["pnl"] = round(row["pnl"], 2)
        row["win_rate"] = round(row["wins"] / row["trades"], 4)
        row["avg_ret"] = round(row["ret"] / row["trades"], 6)
        row.pop("ret")
    return out


# ---------------------------------------------------------------------------
# 亏损归因
# ---------------------------------------------------------------------------
def classify_losses(dataset: dict[str, CodeData], strategy_set: StrategySet,
                    trades: list[dict[str, Any]]) -> dict[str, Any]:
    """给每一笔亏损回合标注原因（首要原因 + 次要原因），并按原因汇总亏损额。"""
    p = strategy_set.rules
    stats: dict[str, dict[str, Any]] = {}
    items: list[dict[str, Any]] = []

    def hit(key: str, pnl: float, ret: float, primary: bool) -> None:
        row = stats.setdefault(key, {"cause": key, "label": LOSS_CAUSES.get(key, key), "trades": 0,
                                     "primary": 0, "pnl": 0.0, "ret": 0.0})
        row["trades"] += 1
        row["primary"] += int(primary)
        row["pnl"] += pnl
        row["ret"] += ret

    for trade in trades:
        pnl = float(trade.get("pnl") or 0.0)
        if pnl >= 0:
            continue
        ret = float(trade.get("ret") or 0.0)
        code = str(trade["code"])
        data = dataset.get(code)
        causes: list[str] = []
        notes: list[str] = []
        kind = exit_kind(trade)
        if data is None:
            causes.append("other")
            notes.append("本地没有该券的决策帧，无法逐条归因")
        else:
            frame = data.frame
            sig = data.signals(p)
            hold = _hold_indices(frame, trade["entry_at"], trade["exit_at"])
            i0 = _entry_index(data, trade)
            regime = frame["idx_regime15"].to_numpy(dtype=object)
            if kind == "index_green" or any(regime[i] == "green" for i in hold):
                causes.append("index_green")
                if kind != "index_green":
                    notes.append("持有期内创业板指15分钟MACD曾转入绿区，但离场由其它条件触发")
            if kind == "force_exit":
                causes.append("force_exit")
            if i0 is not None:
                lows = np.array([_value(frame, int(i), "low") for i in hold], dtype=float)
                if p.entry_style in ("kdj_node", "intraday_habit") and not sig["kdj_at_bottom"][i0]:
                    j0 = _value(frame, i0, "j15l")
                    j_low = np.nanmin([_value(frame, int(i), "j15l") for i in hold]) if len(hold) else j0
                    if np.isfinite(j0) and j_low < j0:
                        causes.append("kdj_not_bottom")
                        notes.append(f"入场时J={j0:.1f}（下行减速即试探），持有期J继续降到"
                                     f"{np.nanmin([j0, j_low]):.1f}，未真正见底")
                if _text(frame, i0, "phase") == "PRE" and _value(frame, i0, "f15_bars") > 0:
                    notes.append("节点前5分钟以形成中的15分钟KDJ试探建仓")
                vr = np.array([_value(frame, int(i), "vr5") for i in hold], dtype=float)
                peak_vr = float(np.nanmax(vr)) if np.isfinite(vr).any() else np.nan
                if not peak_vr >= p.vol_ratio_min:
                    causes.append("no_volume")
                    notes.append(f"持有期5分钟量比最高{peak_vr:.2f}，未达到放量门槛{p.vol_ratio_min:.2f}")
                stk3, stkd, stk15 = (_value(frame, i0, c) for c in ("stk_ret3", "stk_day_ret", "stk_hist15"))
                if np.isfinite(stk3) and np.isfinite(stkd):
                    if (stk3 <= 0 or stkd <= 0) and not stk15 > 0:
                        causes.append("stock_weak")
                        notes.append(f"入场时正股当日{stkd:+.2%}、近15分钟{stk3:+.2%}")
                else:
                    notes.append("正股5分钟数据缺失，无法判断正股强弱")
                level = _value(frame, i0, "c15_breakout_high")
                if p.entry_style == "ma_breakout" and np.isfinite(level) and (lows < level).any():
                    causes.append("fake_breakout")
                level = _value(frame, i0, "c15_low_prev")
                if p.entry_style == "relative_strength" and np.isfinite(level) and (lows < level).any():
                    causes.append("support_failed")
                if p.entry_style == "growth_sync" and not ({"index_green", "stock_weak"} & set(causes)):
                    causes.append("stock_weak")
                    notes.append("创业板进入红区后正股并未联动走强")
            max_gain = trade.get("max_gain")
            if max_gain is not None and float(max_gain) >= SWING_PCT and float(max_gain) - ret >= SELL_GAP_PCT:
                causes.append("missed_sell")
            if not causes:
                causes.append({"stop_loss": "no_rebound", "max_hold": "range_exit"}.get(kind, "other"))
        for position, key in enumerate(causes):
            hit(key, pnl, ret, position == 0)
        items.append({"trade_id": trade["trade_id"], "code": code, "name": data.name if data else "",
                      "day": trade.get("day"), "entry_at": trade["entry_at"], "exit_at": trade["exit_at"],
                      "ret": ret, "pnl": pnl, "exit_kind": kind, "exit_label": EXIT_LABELS.get(kind, kind),
                      "max_gain": trade.get("max_gain"), "causes": causes,
                      "cause_labels": [LOSS_CAUSES.get(c, c) for c in causes], "notes": notes,
                      "stages": [{"stage": s.get("stage"), "at": s.get("at"), "price": s.get("price")}
                                  for s in (trade.get("stages") or [])]})
    items.sort(key=lambda x: x["pnl"])
    causes = sorted(stats.values(), key=lambda r: (r["pnl"], -r["trades"]))
    for row in causes:
        row["pnl"] = round(row["pnl"], 2)
        row["avg_ret"] = round(row["ret"] / row["trades"], 6) if row["trades"] else 0.0
        row.pop("ret")
    losses = [t for t in trades if float(t.get("pnl") or 0.0) < 0]
    return {"trades": len(losses), "pnl": round(sum(float(t["pnl"]) for t in losses), 2),
            "causes": causes, "items": clean_json(items[:MAX_ITEMS])}


# ---------------------------------------------------------------------------
# 应买未买
# ---------------------------------------------------------------------------
def _pools_from_events(events: list[dict[str, Any]]) -> dict[str, set[str]]:
    pools: dict[str, set[str]] = defaultdict(set)
    for event in events:
        if event.get("event_type") == "pool":
            pools[str(event.get("day") or event["occurred_at"])[:10]].update(
                str(c) for c in (event.get("detail") or {}).get("codes") or [])
    return pools


def status_label(status: str, category: str | None = None) -> str:
    if status == "blocked":
        return BLOCK_LABELS.get(category or "unknown", category or "未成交")
    return {"uncovered": "规则未覆盖", "pool": "不在当日监控池"}.get(status, status)


def detect_missed_buys(dataset: dict[str, CodeData], strategy_set: StrategySet,
                       trades: list[dict[str, Any]], events: list[dict[str, Any]]) -> dict[str, Any]:
    """事后扫描"某根收盘 → 其后1小时内最高收盘 ≥ SWING_PCT"的波段，逐个判定策略为什么没吃到。

    判定顺序：当时已持仓/有买入委托 → 不算错失；不在当日监控池 → 选债漏掉；
    规则触发但没下单 → 被哪条限制拦截；规则没触发 → 缺哪些必要条件（附实际值）。
    监控池外的机会与策略无关（各套数量相同），只给数量与少量样例，不进K线标点。
    """
    p = strategy_set.rules
    pools = _pools_from_events(events)
    held: dict[str, list[tuple[pd.Timestamp, pd.Timestamp]]] = defaultdict(list)
    for trade in trades:
        held[str(trade["code"])].append((pd.Timestamp(trade["entry_at"]), pd.Timestamp(trade["exit_at"])))
    buy_signals: dict[str, list[pd.Timestamp]] = defaultdict(list)
    blocks: dict[str, list[tuple[pd.Timestamp, str]]] = defaultdict(list)
    for event in events:
        kind = event.get("event_type")
        code = str(event.get("code"))
        at = pd.Timestamp(event["occurred_at"])
        if kind == "signal" and event.get("side") == "BUY":
            buy_signals[code].append(at)
        elif kind == "blocked":
            blocks[code].append((at, str(event.get("category") or "unknown")))
    for groups in (held, buy_signals, blocks):
        for values in groups.values():
            values.sort()
    valid_minutes = int(strategy_set.account.order_valid_minutes)
    last_entry = rules._hhmm_to_minutes(p.last_entry)
    required = rules._required_keys(p, "t1")

    def occupied(code: str, t: pd.Timestamp) -> bool:
        if any(start <= t <= end for start, end in held.get(code, ())):
            return True
        return any(at <= t <= at + pd.Timedelta(minutes=valid_minutes) for at in buy_signals.get(code, ()))

    def block_category(code: str, t: pd.Timestamp) -> str:
        """最近一次仍然有效的拦截原因（拦截之后若又放过买入信号，说明限制已解除）。"""
        category = "unknown"
        for at, name in blocks.get(code, ()):
            if at > t:
                break
            if at.day != t.day:
                continue
            if any(at < signal <= t for signal in buy_signals.get(code, ())):
                break
            category = name
        return category

    def classify(code: str, data: CodeData, j: int, day_text: str) -> dict[str, Any]:
        frame = data.frame
        base = {"code": code, "name": data.name, "day": day_text, "at": _stamp(frame, j),
                "price": round(_value(frame, j, "close"), 4), "phase": _text(frame, j, "phase"),
                "node": rules.hhmm(frame.at[j, "node_mod"])}
        if code not in pools.get(day_text, set()):
            return {**base, "status": "pool", "status_key": "pool",
                    "reason": "不在当日监控池内，规则没有扫描到它", "missed": []}
        sig = data.signals(p)
        if sig["t1"][j]:
            if not sig["time_ok"][j]:
                category = "time"
            elif not sig["gate_ok"][j]:
                category = "gate"
            else:
                category = block_category(code, pd.Timestamp(frame.at[j, "dt"]))
            return {**base, "status": "blocked", "status_key": f"blocked:{category}", "category": category,
                    "reason": BLOCK_LABELS.get(category, category), "missed": []}
        _met, missed = rules.requirement_notes(p, "t1", sig, j, frame)
        failed: dict[str, dict[str, Any]] = {}
        for item in required:
            options = item if isinstance(item, tuple) else (item,)
            if not any(sig[key][j] for key in options):
                for key in options:
                    failed[key] = _values_at(frame, j, _KEY_VALUES.get(key, ()))
        return {**base, "status": "uncovered", "status_key": "uncovered", "reason": "规则未覆盖",
                "missed": missed, "_failed": failed}

    in_pool: list[dict[str, Any]] = []
    outside: list[dict[str, Any]] = []
    by_status: Counter = Counter()
    by_condition: dict[str, dict[str, Any]] = {}
    captured = 0
    horizon = int(HORIZON_BARS)
    for data in dataset.values():
        frame = data.frame
        day_col = frame["day"].to_numpy()
        close = frame["close"].to_numpy(dtype=float)
        mod = frame["mod"].to_numpy(dtype=float)
        for day in pd.unique(day_col):
            idx = np.flatnonzero(day_col == day)
            n = len(idx)
            if n < 3:
                continue
            # 其后 horizon 根内的最高收盘（事后视角）
            forward = (pd.Series(close[idx]).shift(-1)[::-1].rolling(horizon, min_periods=1).max()
                       [::-1].to_numpy(dtype=float))
            with np.errstate(divide="ignore", invalid="ignore"):
                gain = forward / close[idx] - 1
            day_text = str(pd.Timestamp(day).date())
            k = 0
            while k < n - 1:
                if not (np.isfinite(gain[k]) and gain[k] >= SWING_PCT and mod[idx[k]] <= last_entry):
                    k += 1
                    continue
                first = k
                while k + 1 < n - 1 and np.isfinite(gain[k + 1]) and gain[k + 1] >= SWING_PCT:
                    k += 1
                j = int(idx[first])
                if occupied(data.code, pd.Timestamp(frame.at[j, "dt"])):
                    captured += 1
                else:
                    episode = {**classify(data.code, data, j, day_text), "gain": round(float(gain[first]), 6)}
                    (outside if episode["status"] == "pool" else in_pool).append(episode)
                    if episode["status"] != "pool":
                        by_status[episode["status_key"]] += 1
                        for key, values in episode.pop("_failed", {}).items():
                            row = by_condition.setdefault(
                                key, {"key": key, "label": rules._LABELS.get(key, key),
                                      "count": 0, "only_missing": 0, "values": []})
                            row["count"] += 1
                            if len(episode["missed"]) == 1:
                                row["only_missing"] += 1
                            row["values"].append(values)
                k += 1
    in_pool.sort(key=lambda e: -e["gain"])
    outside.sort(key=lambda e: -e["gain"])
    blocked = [{"category": category, "label": label, "count": by_status[f"blocked:{category}"]}
               for category, label in BLOCK_LABELS.items() if by_status[f"blocked:{category}"]]
    conditions = [{"key": row["key"], "label": row["label"], "count": row["count"],
                   "only_missing": row["only_missing"], "samples": _column_stats(row["values"])}
                  for row in by_condition.values()]
    conditions.sort(key=lambda r: (-r["only_missing"], -r["count"]))
    marks = [{"code": e["code"], "day": e["day"], "at": e["at"], "price": e["price"],
              "kind": f"missed_buy_{e['status']}",
              "text": f"应买未买·{status_label(e['status'], e.get('category'))} +{e['gain']:.2%}"}
             for e in in_pool[:MAX_MARKS]]
    return clean_json({
        "swing_pct": SWING_PCT, "horizon_bars": HORIZON_BARS,
        "episodes": captured + len(in_pool) + len(outside), "captured": captured,
        "in_pool": len(in_pool), "avg_gain": _mean([e["gain"] for e in in_pool]),
        "blocked": {"count": sum(b["count"] for b in blocked), "by_category": blocked},
        "uncovered": {"count": by_status["uncovered"], "by_condition": conditions},
        "pool": {"count": len(outside), "avg_gain": _mean([e["gain"] for e in outside]),
                 "items": outside[:20]},
        "items": in_pool[:MAX_ITEMS], "marks": marks,
    })


# ---------------------------------------------------------------------------
# 应卖未卖
# ---------------------------------------------------------------------------
def _closest(frame: pd.DataFrame, key: str, zone: list[int]) -> dict[str, Any]:
    """顶部区域内"最接近满足"该卖出条件的那一根的实际值。"""
    if key == "kdj_top_turn":
        falling = [i for i in zone if _value(frame, i, "j15l") < _value(frame, i, "j15l_prev")]
        best = max(falling or zone, key=lambda i: _value(frame, i, "j15l"))
        return {"j15l": _value(frame, best, "j15l"), "j15l_prev": _value(frame, best, "j15l_prev"),
                "k15l": _value(frame, best, "k15l"), "d15l": _value(frame, best, "d15l"),
                "falling_bars": float(len(falling))}
    if key == "macd_green":
        best = min(zone, key=lambda i: _value(frame, i, "hist"))
        return {"hist": _value(frame, best, "hist"), "hist_prev5": _value(frame, best, "hist_prev5")}
    best = min(zone, key=lambda i: _value(frame, i, "close") - _value(frame, i, "prev_low5"))
    close, low = _value(frame, best, "close"), _value(frame, best, "prev_low5")
    return {"close": close, "prev_low5": low, "gap": close / low - 1 if low > 0 else np.nan}


def _take_profit_estimate(frame: pd.DataFrame, trade: dict[str, Any], peak: int) -> dict[str, Any]:
    """若在最高点当根收盘触发止盈（次根开盘成交），这笔回合大约能拿到多少收益。"""
    entry = float(trade["entry_price"])
    if peak + 1 >= len(frame) or frame.at[peak + 1, "day"] != frame.at[peak, "day"]:
        return {"tp_price": None, "tp_ret": None}
    price = _value(frame, peak + 1, "open")
    return {"tp_price": round(price, 4), "tp_ret": round(price / entry - 1, 6) if entry and np.isfinite(price) else None}


def detect_missed_sells(dataset: dict[str, CodeData], strategy_set: StrategySet,
                        trades: list[dict[str, Any]]) -> dict[str, Any]:
    """持有期曾出现 ≥SWING_PCT 的收盘浮盈、最终却比最高点少赚 ≥SELL_GAP_PCT 的回合。

    在"顶部区域"（最高点之后、回落未超过 NEAR_PCT 的Bar，最多 NEAR_BARS 根）逐根检查三个卖出条件，
    找出整个区域都不满足的条件——就是它挡住了在顶部附近卖出；并记录区域内最接近满足时的实际值。
    """
    p = strategy_set.rules
    items: list[dict[str, Any]] = []
    by_key: dict[str, dict[str, Any]] = {}
    too_fast = late = 0
    keys = rules.SELL_REQUIREMENTS if p.require_break_prev_low else rules.SELL_REQUIREMENTS[:2]
    for trade in trades:
        max_gain = trade.get("max_gain")
        ret = float(trade.get("ret") or 0.0)
        if max_gain is None or float(max_gain) < SWING_PCT or float(max_gain) - ret < SELL_GAP_PCT:
            continue
        data = dataset.get(str(trade["code"]))
        if data is None:
            continue
        frame = data.frame
        hold = _hold_indices(frame, trade["entry_at"], trade["exit_at"])
        closes = frame["close"].to_numpy(dtype=float)
        pos = int(np.argmax(closes[hold]))
        peak, peak_price = int(hold[pos]), float(closes[hold[pos]])
        close_gain = peak_price / float(trade["entry_price"]) - 1
        if close_gain < SWING_PCT:
            continue                      # 盘中最高价带来的浮盈，收盘口径不够，不算"可落袋"
        item = {"trade_id": trade["trade_id"], "code": trade["code"], "name": data.name,
                "day": trade.get("day"), "entry_at": trade["entry_at"], "exit_at": trade["exit_at"],
                "peak_at": _stamp(frame, peak), "peak_price": round(peak_price, 4),
                "exit_price": trade["exit_price"], "max_gain": round(close_gain, 6), "ret": ret,
                "gap": round(close_gain - ret, 6),
                "notional": round(float(trade["entry_price"]) * float(trade["quantity"]), 2),
                **_take_profit_estimate(frame, trade, peak)}
        zone: list[int] = []
        for i in hold[pos + 1: pos + 1 + NEAR_BARS]:
            if closes[i] < peak_price * (1 - NEAR_PCT):
                break
            zone.append(int(i))
        if not zone:
            too_fast += 1
            items.append({**item, "zone_bars": 0, "blocking": [], "unmet": [],
                          "note": "最高点后立刻跌出顶部区域，拐点确认前来不及卖出"})
            continue
        sig = data.signals(p)
        blocking: dict[str, dict[str, Any]] = {}
        for entry in keys:
            options = entry if isinstance(entry, tuple) else (entry,)
            if not any(sig[key][i] for i in zone for key in options):
                blocking[entry] = _closest(frame, entry, zone)
        _met, missed = rules.requirement_notes(p, "sell", sig, zone[0], frame)
        if not blocking:
            late += 1
        for key, values in blocking.items():
            row = by_key.setdefault(key, {"key": key, "label": rules._LABELS.get(key, key),
                                          "count": 0, "values": []})
            row["count"] += 1
            row["values"].append(values)
        items.append({**item, "zone_at": _stamp(frame, zone[0]), "zone_bars": len(zone),
                      "blocking": list(blocking),
                      "blocking_labels": [rules._LABELS.get(k, k) for k in blocking],
                      "blocking_values": blocking, "unmet": missed,
                      "note": "" if blocking else "顶部区域内规则卖点成立，但实际离场更晚或成交更差（委托未成交/其它条件先行）"})
    items.sort(key=lambda x: -x["gap"])
    conditions = [{"key": row["key"], "label": row["label"], "count": row["count"],
                   **_column_stats(row["values"])} for row in by_key.values()]
    conditions.sort(key=lambda r: -r["count"])
    marks = [{"code": item["code"], "day": item["day"], "at": item["peak_at"], "price": item["peak_price"],
              "kind": "missed_sell_peak",
              "text": f"应卖未卖·最高浮盈+{item['max_gain']:.2%} 实际{item['ret']:+.2%}"}
             for item in items[:MAX_MARKS]]
    return clean_json({
        "count": len(items), "avg_gap": _mean([i["gap"] for i in items]),
        "gain_left": round(sum(i["gap"] * i["notional"] for i in items), 2),
        "too_fast": too_fast, "late_fill": late,
        "avg_tp_ret": _mean([i["tp_ret"] for i in items if i.get("tp_ret") is not None]),
        "tp_gain": round(sum((i["tp_ret"] - i["ret"]) * i["notional"] for i in items
                             if i.get("tp_ret") is not None and i["tp_ret"] > i["ret"]), 2),
        "by_condition": conditions, "items": items[:MAX_ITEMS], "marks": marks,
    })


# ---------------------------------------------------------------------------
# 汇总
# ---------------------------------------------------------------------------
def build_review(dataset: dict[str, CodeData], strategy_set: StrategySet, result: dict[str, Any],
                 events: list[dict[str, Any]], *, version: int, day: str) -> dict[str, Any]:
    """单个策略集一次回放的完整复盘报告（可 JSON 化；由调用方落 rs_review）。"""
    trades = result.get("trades") or []
    losses = classify_losses(dataset, strategy_set, trades)
    missed_buys = detect_missed_buys(dataset, strategy_set, trades, events)
    missed_sells = detect_missed_sells(dataset, strategy_set, trades)
    window = result.get("window") or {}
    marks = [*missed_buys.pop("marks", []), *missed_sells.pop("marks", [])][:MAX_MARKS]
    return clean_json({
        "day": day, "strategy_id": strategy_set.strategy_id, "name": strategy_set.name,
        "version": int(version), "rules_digest": strategy_set.rules.digest(), "source": "replay",
        "window": {"start": window.get("start"), "end": window.get("end"), "days": window.get("days")},
        "summary": {"trades": len(trades), "wins": sum(1 for t in trades if float(t.get("pnl") or 0) > 0),
                    "pnl": round(sum(float(t.get("pnl") or 0.0) for t in trades), 2),
                    "losses": losses["trades"],
                    "fees": round(sum(float(t.get("entry_fee") or 0) + float(t.get("exit_fee") or 0)
                                      for t in trades), 2),
                    "exits": summarize_exits(trades)},
        "losses": losses, "missed_buys": missed_buys, "missed_sells": missed_sells,
        "marks": marks,
        "params": {"swing_pct": SWING_PCT, "horizon_bars": HORIZON_BARS, "sell_gap_pct": SELL_GAP_PCT,
                   "near_pct": NEAR_PCT, "near_bars": NEAR_BARS},
        "notes": [
            f"应买未买为事后视角：某根5分钟收盘价买入、其后{HORIZON_BARS}根内最高收盘价高出≥{SWING_PCT:.1%}记为一次机会（未扣成本）；"
            "已持仓或已有买入委托期间的机会不计为错失",
            "监控池外的机会只统计数量（选债问题，与买卖规则无关），K线标点只标监控池内的错失",
            f"应卖未卖：持有期最高收盘浮盈≥{SWING_PCT:.1%}，且比实际收益高出≥{SELL_GAP_PCT:.1%}；"
            f"在最高点之后的顶部区域（回落≤{NEAR_PCT:.1%}，最多{NEAR_BARS}根）逐根检查卖出条件",
            "亏损原因按首要/次要依次列出；同一回合可能命中多条，因此各原因笔数之和大于亏损笔数",
        ],
    })
