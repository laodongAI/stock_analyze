# -*- coding: utf-8 -*-
"""策略集自动迭代：复盘归因 → 有界单步候选 → 过拟合护栏回放 → 新版本（只追加）→ 并行模拟 → 实测晋升/淘汰。

每个交易日 15:20 自动跑一轮（也可手动触发）。对每套策略集：
1. 用主力版本回放最近 30 个已收盘交易日并采集事件，生成复盘报告（落 rs_review）；
2. 按归因提出候选：每个候选只在父版本基础上改 1~2 个责任参数，且只走一步；
3. 护栏：前 20 日训练 / 后 10 日检验；父版本与候选都要训练期 ≥20 笔、检验期 ≥8 笔；
   候选检验期净收益 > 父版本；成本翻倍回放后检验期仍为正；检验期回撤不比父版本差超过 1 个百分点；
   参数不越界。全部通过才进入下一步，否则只留复盘与候选评估记录；
4. 通过者里取检验期净收益最高的一个 → 追加新版本（origin=evolution），自动启用实时模拟与父版本并行验证；
   主力版本此时不变；
5. 实测晋升：新版本模拟 ≥3 个交易日且 ≥10 笔后，与父版本同期比较，净收益不低于且回撤不更差 → 升为主力、
   父版本停止模拟；10 个交易日仍未通过 → 自动停用并记录。

红线：只读本地沉淀、只写 rs_* 表；不发网络请求、不触碰真实交易。
主力切换只发生在模拟层，人工随时可以手动指定任意版本为主力。
"""
from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Callable

import numpy as np
import pandas as pd

from . import store, strategy_set_rules as rules, strategy_set_store as rs_store
from . import strategy_set_review as review_mod
from .log import get_logger
from .strategy_set_presets import StrategySet

log = get_logger("strategy_set_evolution")

WINDOW_DAYS = 30
RUN_AT = (15, 20)
# 过拟合护栏（用户已确认）：候选必须全部通过才会生成新版本
GUARD: dict[str, Any] = {
    "min_train_trades": 20, "min_test_trades": 8,
    "max_drawdown_slack": 0.01,       # 检验期回撤最多比父版本差 1 个百分点
    "cost_scale": 2.0,                # 成本翻倍压力回放（佣金/滑点/最低佣金同比放大）
    "max_candidates": 12,
}
# 实测晋升门槛（用户已确认）
PROMOTION: dict[str, Any] = {"min_days": 3, "min_trades": 10, "expire_days": 10,
                             # 每套策略集同时处于"模拟实测中"的自动迭代版本上限：主力未被替换时每日都会迭代一轮，
                             # 不设上限的话 10 个交易日内会累积近十个几乎相同的子版本并行跑模拟
                             "max_pending": 3}

PARAM_LABELS: dict[str, str] = {
    "vol_ratio_min": "反弹放量门槛（同时刻量比）", "j_bottom": "KDJ底部J阈值", "j_decel": "KDJ下行减速J上限",
    "k_bottom_max": "KDJ底部K上限", "j_top": "KDJ顶部J阈值", "stop_loss_pct": "止损幅度",
    "max_hold_bars": "最长持有（5分钟Bar）", "reentry_cooldown_bars": "再入场冷却（5分钟Bar）",
    "gate_vol_ratio": "门禁放量（指数同时刻量比）", "panic_drop_pct": "暴跌跌幅", "panic_vol_ratio": "暴跌量比",
    "take_profit_pct": "止盈幅度", "entry_phases": "建仓相位", "require_break_prev_low": "卖出需跌破前一根5分钟低点",
    "exit_on_index_green": "指数转绿离场", "gate_mode": "门禁模式", "require_stock_strong": "满仓需正股走强",
    "require_stock_entry": "试探建仓需正股走强", "require_above_ma20": "满仓需站上MA20",
    "green_mode": "5分钟MACD绿柱口径",
}
PARAM_OPTIONS_TEXT: dict[str, dict[Any, str]] = {
    "exit_on_index_green": {"all": "清仓", "half": "减仓一半", "off": "不处理"},
    "gate_mode": {"red": "红区可开仓", "red_volume": "红区且放量"},
    "green_mode": {"state": "处于绿柱", "cross": "由红转绿当根"},
}


def _plain(value: Any) -> Any:
    return rs_store.clean_json(value)


def format_param(name: str, value: Any) -> str:
    if isinstance(value, bool):
        return "开" if value else "关"
    if name in PARAM_OPTIONS_TEXT:
        return PARAM_OPTIONS_TEXT[name].get(value, str(value))
    if name in ("stop_loss_pct", "take_profit_pct"):
        return "关闭" if name == "take_profit_pct" and not value else f"{float(value):.1%}"
    if name == "panic_drop_pct":
        return f"{float(value):.1f}%"
    if name in ("max_hold_bars", "reentry_cooldown_bars"):
        return f"{int(round(float(value)))}根"
    if isinstance(value, (tuple, list)):
        return "/".join(str(v) for v in value)
    if isinstance(value, float):
        return f"{value:.3g}"
    return str(value)


@dataclass
class Candidate:
    rules: rules.RuleParams
    changes: list[dict[str, Any]]
    evidence: str
    target: str          # loss / missed_buy / missed_sell / explore
    key: str = ""


def _change(p: rules.RuleParams, name: str, value: Any) -> dict[str, Any]:
    old = getattr(p, name)
    return {"param": name, "label": PARAM_LABELS.get(name, name), "from": _plain(old), "to": _plain(value),
            "from_text": format_param(name, old), "to_text": format_param(name, value)}


def _step_value(p: rules.RuleParams, name: str, direction: int) -> Any:
    """在当前值基础上走一步（当前值 ± 步长）。只校验上下界、不吸附到绝对网格：
    预设默认值不一定落在网格上（如 vol_ratio_min=1.25），吸附会让"一档"忽大忽小甚至被误判越界。"""
    low, high, size = rules.PARAM_BOUNDS[name]
    value = round(float(getattr(p, name)) + direction * size, 6)
    if value < low - 1e-9 or value > high + 1e-9:
        raise ValueError(f"{name}={value} 超出可调范围 [{low}, {high}]")
    return value


def in_bounds(name: str, value: Any) -> bool:
    """参数值是否在允许范围内（数值型看上下界，枚举型看可选项）。"""
    if name in rules.PARAM_BOUNDS:
        low, high, _size = rules.PARAM_BOUNDS[name]
        try:
            number = float(value)
        except (TypeError, ValueError):
            return False
        return low - 1e-9 <= number <= high + 1e-9
    if name in rules.PARAM_OPTIONS:
        normalized = tuple(value) if name == "entry_phases" else value
        return normalized in rules.PARAM_OPTIONS[name]
    return False


def propose(strategy_set: StrategySet, review: dict[str, Any]) -> dict[str, Any]:
    """按复盘归因提出有界单步候选。返回 {candidates, notes}；候选顺序即优先级。"""
    p = strategy_set.rules
    out: list[Candidate] = []
    notes: list[str] = []
    seen: set[str] = set()

    def add(target: str, evidence: str, *changes: dict[str, Any]) -> None:
        try:
            new_rules = p.with_overrides(**{c["param"]: c["to"] for c in changes})
            new_rules.validate()
        except (ValueError, TypeError):
            return
        if not all(in_bounds(c["param"], c["to"]) for c in changes):
            return
        digest = new_rules.digest()
        if digest in seen or digest == p.digest():
            return
        seen.add(digest)
        out.append(Candidate(rules=new_rules, changes=list(changes), evidence=evidence, target=target, key=digest))

    def nudge(target: str, evidence: str, name: str, direction: int) -> None:
        try:
            value = _step_value(p, name, direction)
        except ValueError:
            return
        add(target, evidence, _change(p, name, value))

    def option(target: str, evidence: str, name: str, value: Any, *more: Any) -> None:
        pairs = [(name, value), *more]
        add(target, evidence, *[_change(p, n, v) for n, v in pairs])

    def loss(key: str) -> dict[str, Any] | None:
        return next((c for c in ((review.get("losses") or {}).get("causes") or []) if c["cause"] == key), None)

    def strong(key: str, minimum: int = 3) -> dict[str, Any] | None:
        row = loss(key)
        return row if row and int(row["primary"]) >= minimum else None

    def cond(key: str, section: str = "uncovered") -> dict[str, Any] | None:
        """复盘报告里某条条件的统计：应买未买在 missed_buys.uncovered.by_condition，应卖未卖在 missed_sells.by_condition。"""
        if section == "uncovered":
            items = ((review.get("missed_buys") or {}).get("uncovered") or {}).get("by_condition") or []
        else:
            items = ((review.get("missed_sells") or {}).get("by_condition")) or []
        return next((c for c in items if c["key"] == key), None)

    # ---- 亏损归因：让入场/离场更贴近归因 ----
    row = strong("stock_weak")
    if row and not p.require_stock_entry:
        option("loss", f"亏损中{row['trades']}笔命中“正股走弱”（首要{row['primary']}笔，合计{float(row['pnl']):.0f}元）："
                       "试探建仓也要求正股走强", "require_stock_entry", True)
    row = strong("kdj_not_bottom")
    if row:
        nudge("loss", f"“KDJ未真正见底即入场”{row['trades']}笔（首要{row['primary']}笔）：底部J阈值下调一档，要求更深的底部才试探",
              "j_bottom", -1)
        nudge("loss", "同上：收紧“下行减速”的J上限，减速试探更严格", "j_decel", -1)
    for key, text in (("no_volume", "“无放量反弹”：提高加仓的放量门槛，无放量时不再加仓"),
                      ("fake_breakout", "“假突破”居多：突破需要的放量提高一档")):
        row = strong(key)
        if row:
            nudge("loss", f"{text}（{row['trades']}笔，首要{row['primary']}笔）", "vol_ratio_min", 1)
    row = strong("support_failed")
    if row:
        nudge("loss", f"“抗跌失败”{row['trades']}笔：止损收紧一档，跌破支撑后更快离场", "stop_loss_pct", -1)
    row = strong("index_green")
    if row and p.exit_on_index_green != "all":
        for value in (["half", "all"] if p.exit_on_index_green == "off" else ["all"]):
            option("loss", f"“持有期创业板指转入绿区”{row['trades']}笔（首要{row['primary']}笔）：指数转绿时"
                           f"{format_param('exit_on_index_green', value)}", "exit_on_index_green", value)
    row = strong("force_exit")
    if row:
        nudge("loss", f"“尾盘强平出局”{row['trades']}笔：缩短最长持有一档，不把仓位拖到尾盘", "max_hold_bars", -1)
    row = strong("no_rebound")
    if row and p.entry_style in ("kdj_node", "intraday_habit"):
        nudge("loss", f"“入场后无反弹·直接止损”{row['trades']}笔：底部J阈值下调一档", "j_bottom", -1)

    # ---- 应卖未卖：拐点确认类卖点在5分钟粒度下来不及 → 止盈 ----
    missed_sells = review.get("missed_sells") or {}
    row = strong("missed_sell")
    if row and float(p.take_profit_pct) < 0.01:
        option("missed_sell",
               f"“应卖未卖”{int(missed_sells.get('count') or 0)}笔，平均比最高点少赚{float(missed_sells.get('avg_gap') or 0):.2%}；"
               f"其中{int(missed_sells.get('too_fast') or 0)}笔在最高点次根就跌出顶部区域，拐点确认类卖点来不及。"
               f"若在最高点当根触发止盈（次根开盘成交），估算可多赚约{float(missed_sells.get('tp_gain') or 0):.0f}元",
               "take_profit_pct", 0.01)
    c = cond("kdj_top_turn", "missed_sells")
    if c and int(c["count"]) >= 2:
        j_max = float(c.get("j15l") or 0)
        try:
            value = _step_value(p, "j_top", -1)
            if j_max >= value:
                nudge("missed_sell", f"顶部区域被“15分钟KDJ高位拐头”挡住{c['count']}笔（区域内J最高约{j_max:.0f}）："
                                     f"顶部J阈值下调一档到{float(value):.0f}即可满足", "j_top", -1)
            else:
                notes.append(f"顶部区域被“15分钟KDJ高位拐头”挡住{c['count']}笔，但区域内J最高只到{j_max:.0f}，"
                             "阈值下调一档仍够不着，暂不调整")   # 够不着就不提候选：避免靠偶然效应通过护栏
        except ValueError:
            pass
    c = cond("break_prev_low", "missed_sells")
    if c and int(c["count"]) >= 2 and p.require_break_prev_low:
        option("missed_sell", f"顶部区域被“跌破前一根5分钟最低点”挡住{c['count']}次：卖出不再要求破前低", "require_break_prev_low", False)
    c = cond("macd_green", "missed_sells")
    if c and int(c["count"]) >= 2 and p.green_mode == "cross":
        option("missed_sell", f"顶部区域被“5分钟MACD绿柱”挡住{c['count']}次：绿柱口径由“由红转绿当根”放宽为“处于绿柱”",
               "green_mode", "state")

    # ---- 应买未买：只对"只差一条"且差得不多的情况放宽 ----
    for key in ("vol_ok", "momentum_up", "breakout15"):
        c = cond(key)
        if not c or int(c["only_missing"]) < 3:
            continue
        samples = c.get("samples") or {}
        median = samples.get("vr5" if key == "momentum_up" else "c15_vr")
        if median is None:
            continue
        try:
            value = _step_value(p, "vol_ratio_min", -1)
        except ValueError:
            break
        if value > float(median):
            notes.append(f"应买未买{c['only_missing']}次只差“{c['label']}”，但当时量比中位数{float(median):.2f}，"
                         "降一档门槛仍覆盖不到，暂不调整")
            break
        option("missed_buy", f"应买未买{c['only_missing']}次只差“{c['label']}”：当时量比中位数{float(median):.2f}，"
                             f"门槛降一档到{value:.2f}即可覆盖", "vol_ratio_min", value)
        break
    c = cond("kdj_near_bottom")
    if c and int(c["only_missing"]) >= 3:
        samples = c.get("samples") or {}
        j_median, k_median = samples.get("j15l"), samples.get("k15l")
        if j_median is not None:
            try:
                value = _step_value(p, "j_bottom", 1)
                if float(p.j_bottom) < float(j_median) <= value:
                    option("missed_buy", f"应买未买{c['only_missing']}次只差“{c['label']}”：当时J中位数{float(j_median):.1f}，"
                                         f"底部J阈值上调一档到{value:.0f}", "j_bottom", value)
            except ValueError:
                pass
        if k_median is not None and float(k_median) > float(p.k_bottom_max):
            try:
                value = _step_value(p, "k_bottom_max", 1)
                if float(k_median) <= value:
                    option("missed_buy", f"应买未买{c['only_missing']}次只差“{c['label']}”：当时K中位数{float(k_median):.1f}，"
                                         f"底部K上限上调一档到{value:.0f}", "k_bottom_max", value)
            except ValueError:
                pass
    c = cond("in_window")
    if c and int(c["only_missing"]) >= 3:
        missing = [phase for phase in ("PRE", "POST")
                   if (c.get("samples") or {}).get("phase_dist", {}).get(phase) and phase not in p.entry_phases]
        if missing:
            phases = tuple(phase for phase in rules.PHASES if phase in set(p.entry_phases) | set(missing))
            option("missed_buy", f"应买未买{c['only_missing']}次只差“{c['label']}”：发生在{'/'.join(missing)}相位，放宽建仓相位",
                   "entry_phases", phases)
    if p.require_stock_entry:
        c = cond("stock_strong")
        if c and int(c["only_missing"]) >= 5:
            option("missed_buy", f"应买未买{c['only_missing']}次只差“{c['label']}”：试探建仓不再要求正股走强",
                   "require_stock_entry", False)
    if p.entry_style == "panic_rebound":
        c = cond("recent_panic")
        if c and int(c["only_missing"]) >= 2:
            samples = c.get("samples") or {}
            drop, volume = samples.get("c15_ret"), samples.get("c15_vr")
            if drop is not None:
                try:
                    value = _step_value(p, "panic_drop_pct", -1)
                    if -float(drop) * 100 >= value:
                        option("missed_buy", f"应买未买{c['only_missing']}次只差“{c['label']}”：当时15分钟跌幅中位数"
                                             f"{float(drop):.2%}，暴跌跌幅门槛下调到{value:.1f}%", "panic_drop_pct", value)
                except ValueError:
                    pass
            if volume is not None:
                try:
                    value = _step_value(p, "panic_vol_ratio", -1)
                    if float(volume) >= value:
                        option("missed_buy", f"应买未买{c['only_missing']}次只差“{c['label']}”：当时量比中位数"
                                             f"{float(volume):.2f}，暴跌量比门槛下调到{value:.2f}", "panic_vol_ratio", value)
                except ValueError:
                    pass

    # ---- 门禁拦截：红区门禁是硬规则，不自动放宽 ----
    gate_blocked = next((int(b["count"]) for b in ((review.get("missed_buys") or {}).get("blocked") or {}).get("by_category", [])
                         if b["category"] == "gate"), 0)
    if gate_blocked >= 10:
        if p.gate_mode == "red_volume":
            median = ((cond("gate_ok") or {}).get("samples") or {}).get("idx_vr15")
            if median is not None:
                try:
                    value = _step_value(p, "gate_vol_ratio", -1)
                    if value <= float(median):
                        option("missed_buy", f"应买未买{gate_blocked}次被门禁拦下（红区但未放量）：指数同时刻量比中位数"
                                             f"{float(median):.2f}，门禁放量门槛下调一档到{value:.2f}", "gate_vol_ratio", value)
                except ValueError:
                    pass
            option("missed_buy", f"应买未买{gate_blocked}次被门禁拦下（红区但未放量）：门禁放宽为“红区即可开仓”",
                   "gate_mode", "red")
        else:
            notes.append(f"门禁拦下{gate_blocked}次事后看可行的机会；“创业板指红绿区”是硬规则，自动迭代不放宽门禁")

    # ---- 兜底探索：归因没有给出方向时，也给出少量单步候选交给护栏裁决（总数不超过 6 个）----
    if len(out) < 4:
        for name, direction in (("vol_ratio_min", -1), ("vol_ratio_min", 1), ("j_bottom", -1), ("j_bottom", 1),
                                ("stop_loss_pct", -1), ("stop_loss_pct", 1)):
            if len(out) >= 6:
                break
            nudge("explore", "归因未给出明确方向，探索性单步调整（是否采用由护栏裁决）", name, direction)
        if len(out) < 6 and float(p.take_profit_pct) < 0.01:
            option("explore", "探索性：启用 1% 止盈（是否采用由护栏裁决）", "take_profit_pct", 0.01)
    return {"candidates": out[:int(GUARD["max_candidates"])], "notes": notes}


# ---------------------------------------------------------------------------
# 回放与护栏
# ---------------------------------------------------------------------------
def split_days(days: list[str]) -> tuple[set[str], set[str]]:
    """前 2/3 训练 / 后 1/3 检验（30 日 → 20 / 10）。"""
    days = sorted(str(d)[:10] for d in days)
    n_test = min(max(3, round(len(days) / 3)), max(1, len(days) - 3))
    return set(days[:len(days) - n_test]), set(days[len(days) - n_test:])


def window_stats(item: dict[str, Any], days: set[str]) -> dict[str, Any]:
    """一段日期窗口内的回放成绩：回合按开仓日归属；回撤按窗口内权益曲线计算。"""
    trades = [t for t in (item.get("trades") or []) if str(t.get("day"))[:10] in days]
    pnl = sum(float(t.get("pnl") or 0.0) for t in trades)
    fees = sum(float(t.get("entry_fee") or 0.0) + float(t.get("exit_fee") or 0.0) for t in trades)
    peak = drawdown = 0.0
    for point in item.get("equity") or []:
        if str(point.get("dt"))[:10] not in days:
            continue
        value = float(point["equity"])
        peak = max(peak, value) if peak else value
        if peak > 0:
            drawdown = max(drawdown, (peak - value) / peak)
    wins = sum(1 for t in trades if float(t.get("pnl") or 0.0) > 0)
    return {"days": len(days), "trades": len(trades), "wins": wins, "pnl": round(pnl, 2),
            "fees": round(fees, 2), "win_rate": round(wins / len(trades), 4) if trades else 0.0,
            "avg_ret": round(float(np.mean([float(t.get("ret") or 0.0) for t in trades])), 6) if trades else 0.0,
            "max_drawdown": round(drawdown, 6)}


def _replay(dataset: dict, days: list[str], sets: list[StrategySet], versions: dict[str, int] | None = None, *,
            cost_scale: float = 1.0, sink: Callable[[str, dict], None] | None = None) -> dict[str, dict]:
    from .strategy_set_engine import replay

    result = replay(dataset, list(sets), versions=versions, days=days, sink=sink, cost_scale=cost_scale)
    return {item["strategy_id"]: item for item in result["sets"]}


def _guard_rows(parent: dict[str, Any], train: dict[str, Any], test: dict[str, Any],
                changes: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    def row(key: str, label: str, ok: bool, detail: str) -> dict[str, Any]:
        return {"key": key, "label": label, "ok": bool(ok), "detail": detail}

    changes = changes or []
    return [
        row("in_bounds", "参数在允许范围内", bool(changes) and all(in_bounds(c["param"], c["to"]) for c in changes),
            "；".join(f"{c['label']} {c['from_text']}→{c['to_text']}" for c in changes)),
        row("train_samples", f"训练期笔数 ≥ {GUARD['min_train_trades']}", train["trades"] >= GUARD["min_train_trades"],
            f"候选 {train['trades']} 笔（父版本 {parent['train']['trades']} 笔）"),
        row("test_samples", f"检验期笔数 ≥ {GUARD['min_test_trades']}", test["trades"] >= GUARD["min_test_trades"],
            f"候选 {test['trades']} 笔（父版本 {parent['test']['trades']} 笔）"),
        row("test_beats_parent", "检验期净收益 > 父版本", test["pnl"] > parent["test"]["pnl"],
            f"候选 {test['pnl']:+.0f}（{test['trades']} 笔）/ 父版本 {parent['test']['pnl']:+.0f}"),
        row("drawdown", f"检验期回撤不比父版本差超过 {GUARD['max_drawdown_slack']:.0%}",
            test["max_drawdown"] <= parent["test"]["max_drawdown"] + GUARD["max_drawdown_slack"] + 1e-12,
            f"候选 {test['max_drawdown']:.2%} / 父版本 {parent['test']['max_drawdown']:.2%}"),
    ]


def _cost_row(stress: dict[str, Any]) -> dict[str, Any]:
    return {"key": "cost_double", "label": f"成本翻倍（×{GUARD['cost_scale']:g}）回放后检验期仍为正",
            "ok": stress["pnl"] > 0, "detail": f"成本翻倍后检验期 {stress['pnl']:+.0f}（{stress['trades']} 笔）"}


def guard_config() -> dict[str, Any]:
    return {"window_days": WINDOW_DAYS, "split": "前2/3训练 / 后1/3检验", **GUARD}


def _existing_block(strategy_id: str, rules_digest: str) -> tuple[str, str]:
    """生成新版本前的两道闸：同样的参数组合已经存在就不重复生成；实测中的新版本数量有上限。

    返回 (decision, note)；两道闸都通过时返回 ("", "")。
    """
    versions = rs_store.list_versions(strategy_id)
    configs = {c["version"]: c for c in rs_store.list_run_configs() if c["strategy_id"] == strategy_id}
    twin = next((v for v in versions if v.get("rules_digest") == rules_digest), None)
    if twin is not None:
        config = configs.get(int(twin["version"]), {})
        state = ("当前主力" if config.get("is_active") else "正在模拟实测" if config.get("paper_enabled")
                 else "已停用")
        return "duplicate_version", f"同样的参数组合已存在：v{twin['version']}（{state}），不重复生成"
    pending = [v for v in versions if v["origin"] == "evolution"
               and configs.get(int(v["version"]), {}).get("paper_enabled")
               and not configs.get(int(v["version"]), {}).get("is_active")]
    if len(pending) >= int(PROMOTION["max_pending"]):
        return "pending_full", (f"已有 {len(pending)} 个自动迭代版本在并行实测（上限 {PROMOTION['max_pending']} 个），"
                                "等它们晋升或淘汰后再生成新版本")
    return "", ""


def _attribution(review: dict[str, Any], parent_train: dict, parent_test: dict, trigger: str) -> dict[str, Any]:
    causes = review["losses"]["causes"]
    buys, sells = review["missed_buys"], review["missed_sells"]
    return {
        "trigger": trigger,
        "review_day": review.get("day"),
        "top_loss_causes": [{"cause": c["cause"], "label": c["label"], "trades": c["trades"],
                             "primary": c["primary"], "pnl": c["pnl"]} for c in causes[:5]],
        "missed_buys": {"in_pool": buys["in_pool"], "blocked": buys["blocked"]["count"],
                        "uncovered": buys["uncovered"]["count"], "pool": buys["pool"]["count"],
                        "blocked_by": [(b["category"], b["count"]) for b in buys["blocked"]["by_category"]]},
        "missed_sells": {"count": sells["count"], "too_fast": sells["too_fast"],
                         "avg_gap": sells["avg_gap"], "tp_gain": sells["tp_gain"]},
        "parent": {"train": parent_train, "test": parent_test},
    }


def iterate_strategy(dataset: dict, days: list[str], strategy_set: StrategySet, version: int, day: str, *,
                     trigger: str = "manual", iterate: bool = True) -> dict[str, Any]:
    """对一套策略集走完"复盘 → 候选 → 护栏 → 版本"全流程，并把复盘与迭代记录落库。"""
    sid = strategy_set.strategy_id
    events: list[dict[str, Any]] = []

    def sink(kind: str, record: dict[str, Any]) -> None:
        if kind == "event":
            events.append(record)

    parent = _replay(dataset, days, [strategy_set], {sid: int(version)}, sink=sink)[sid]
    review = review_mod.build_review(dataset, strategy_set, parent, events, version=int(version), day=day)
    rs_store.save_review(day, sid, int(version), review)
    train_days, test_days = split_days(days)
    parent_train, parent_test = window_stats(parent, train_days), window_stats(parent, test_days)
    attribution = _attribution(review, parent_train, parent_test, trigger)
    rows: list[dict[str, Any]] = []
    to_version: int | None = None

    if not iterate:
        decision, note = "review_only", "仅生成复盘，不评估候选"
    else:
        proposal = propose(strategy_set, review)
        attribution["proposal_notes"] = proposal["notes"]
        candidates = proposal["candidates"]
        enough = (parent_train["trades"] >= GUARD["min_train_trades"]
                  and parent_test["trades"] >= GUARD["min_test_trades"])
        if not candidates:
            decision, note = "no_candidates", "归因没有给出可评估的候选"
        elif not enough:
            decision = "insufficient_samples"
            note = (f"父版本样本不足：训练期 {parent_train['trades']} 笔 / 检验期 {parent_test['trades']} 笔，"
                    f"需分别 ≥{GUARD['min_train_trades']} / ≥{GUARD['min_test_trades']}；{len(candidates)} 个候选不做回放评估")
            rows = [{"index": n, "changes": c.changes, "evidence": c.evidence, "target": c.target,
                     "rules_digest": c.key, "checks": [], "passed": False} for n, c in enumerate(candidates)]
        else:
            # 候选会话用临时 strategy_id 区分（回放按 strategy_id 建会话）；结果不落账本
            cand_sets = [replace(strategy_set, strategy_id=f"{sid}#c{n}", rules=c.rules)
                         for n, c in enumerate(candidates)]
            results = _replay(dataset, days, cand_sets)
            for n, cand in enumerate(candidates):
                item = results[cand_sets[n].strategy_id]
                row = {"index": n, "changes": cand.changes, "evidence": cand.evidence, "target": cand.target,
                       "rules_digest": cand.key, "train": window_stats(item, train_days),
                       "test": window_stats(item, test_days), "trades": len(item.get("trades") or []),
                       "metrics": item.get("metrics")}
                row["checks"] = _guard_rows({"train": parent_train, "test": parent_test}, row["train"], row["test"],
                                            cand.changes)
                rows.append(row)
            survivors = [r for r in rows if all(check["ok"] for check in r["checks"])]
            if survivors:
                stress = _replay(dataset, days, [cand_sets[r["index"]] for r in survivors],
                                 cost_scale=float(GUARD["cost_scale"]))
                for r in survivors:
                    r["stress_test"] = window_stats(stress[cand_sets[r["index"]].strategy_id], test_days)
                    r["checks"].append(_cost_row(r["stress_test"]))
            for r in rows:
                r["passed"] = bool(r["checks"]) and all(check["ok"] for check in r["checks"])
            passed = sorted((r for r in rows if r["passed"]), key=lambda r: (-r["test"]["pnl"], r["test"]["max_drawdown"]))
            if not passed:
                decision = "no_candidate_passed"
                failed = {}
                for r in rows:
                    for check in r["checks"]:
                        if not check["ok"]:
                            failed[check["label"]] = failed.get(check["label"], 0) + 1
                note = f"{len(rows)} 个候选均未通过护栏；未通过项统计：" + "、".join(
                    f"{label}×{count}" for label, count in sorted(failed.items(), key=lambda x: -x[1]))
            else:
                best = passed[0]
                picked = candidates[best["index"]]
                decision, note = _existing_block(sid, picked.key)
                if decision:
                    note = (f"{len(passed)}/{len(rows)} 个候选通过护栏，最优候选：{picked.evidence}；{note}")
                else:
                    created = rs_store.save_version(
                        strategy_set.with_rules(picked.rules), actor="evolution",
                        reason=f"自动迭代：{picked.evidence}", change_summary=best["changes"],
                        parent_version=int(version), origin="evolution",
                        attribution={"trigger": trigger, "evidence": picked.evidence, "target": picked.target,
                                     "parent": {"train": parent_train, "test": parent_test},
                                     "candidate": {"train": best["train"], "test": best["test"],
                                                   "stress_test": best.get("stress_test")},
                                     "guards": best["checks"], "review_day": day})
                    rs_store.set_run_config(sid, int(created["version"]), paper_enabled=True, is_active=False,
                                            updated_by="evolution")
                    to_version = int(created["version"])
                    decision = "new_version"
                    note = (f"{len(passed)}/{len(rows)} 个候选通过护栏，采纳：{picked.evidence}；"
                            f"检验期 {best['test']['pnl']:+.0f}（父版本 {parent_test['pnl']:+.0f}），"
                            f"新版本 v{to_version} 已进入模拟并行验证，主力仍为 v{version}")
    iteration_id = f"{day}-{sid}-v{version}" if trigger == "auto" else uuid.uuid4().hex[:12]
    record = {"iteration_id": iteration_id, "day": day, "strategy_id": sid, "from_version": int(version),
              "to_version": to_version, "attribution": attribution, "candidates": rs_store.clean_json(rows),
              "guards": guard_config(), "decision": decision, "note": note}
    rs_store.save_iteration(iteration_id, day=day, strategy_id=sid, from_version=int(version), to_version=to_version,
                            attribution=attribution, candidates=rows, guards=guard_config(),
                            decision=decision, note=note)
    return record


# ---------------------------------------------------------------------------
# 实测晋升 / 淘汰
# ---------------------------------------------------------------------------
def _drawdown(daily: list[dict[str, Any]]) -> float:
    """逐日已实现盈亏的回撤（元）。"""
    equity = peak = drawdown = 0.0
    for row in daily:
        equity += float(row["pnl"])
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    return round(drawdown, 2)


def trading_days_between(start: str, end: str) -> int:
    """(start, end] 内的交易日个数。"""
    day = pd.Timestamp(start).date() + timedelta(days=1)
    last = pd.Timestamp(end).date()
    count = 0
    while day <= last:
        count += int(store.is_trading_day(day))
        day += timedelta(days=1)
    return count


def promote_pending(today: str | None = None) -> list[dict[str, Any]]:
    """检查所有"自动迭代产生、正在模拟、尚未主力"的版本：达标则晋升，超期则停用。"""
    rs_store.ensure_schema()
    today = str(today or store._exchange_local_datetime().date())[:10]
    out: list[dict[str, Any]] = []
    for record in rs_store.list_versions():
        if record["origin"] != "evolution":
            continue
        sid, version = record["strategy_id"], int(record["version"])
        parent_version = record.get("parent_version")
        config = rs_store.get_run_config(sid, version)
        if config["is_active"] or not config["paper_enabled"]:
            continue
        traded_days = rs_store.trading_days_with_trades("paper", sid, version)
        metrics = rs_store.trade_metrics("paper", sid, version)
        elapsed = trading_days_between(str(record["created_at"])[:10], today)
        eligible = (len(traded_days) >= PROMOTION["min_days"] and metrics["trades"] >= PROMOTION["min_trades"])
        expired = elapsed >= PROMOTION["expire_days"]
        if not eligible and not expired:
            continue
        since = traded_days[0] if traded_days else today
        child = rs_store.trade_metrics("paper", sid, version, since=since)
        parent = (rs_store.trade_metrics("paper", sid, int(parent_version), since=since)
                  if parent_version else {"pnl": 0.0, "trades": 0})
        child_dd = _drawdown(rs_store.daily_pnl("paper", sid, version, since=since))
        parent_dd = (_drawdown(rs_store.daily_pnl("paper", sid, int(parent_version), since=since))
                     if parent_version else 0.0)
        passed = eligible and child["pnl"] >= parent["pnl"] and child_dd <= parent_dd + 1e-6
        base = {"day": today, "strategy_id": sid, "from_version": parent_version, "to_version": version,
                "attribution": {"trigger": "promotion", "since": since, "child": child, "parent": parent,
                                "child_drawdown": child_dd, "parent_drawdown": parent_dd,
                                "paper_days": len(traded_days), "elapsed_days": elapsed},
                "candidates": [], "guards": {"promotion": PROMOTION}}
        if passed:
            rs_store.set_run_config(sid, version, is_active=True, updated_by="evolution")
            if parent_version and int(parent_version) != version:
                rs_store.set_run_config(sid, int(parent_version), paper_enabled=False, updated_by="evolution")
            decision, note = "promoted_by_paper", (
                f"模拟实测 {len(traded_days)} 个交易日 {child['trades']} 笔：净收益 {child['pnl']:+.0f}"
                f"（父版本 {parent['pnl']:+.0f}），回撤 {child_dd:.0f}（父版本 {parent_dd:.0f}）；升为主力，父版本停止模拟")
        else:
            rs_store.set_run_config(sid, version, paper_enabled=False, updated_by="evolution")
            decision = "paper_failed"
            note = (f"{elapsed} 个交易日的模拟实测未达标（{metrics['trades']} 笔，净收益 {metrics['pnl']:+.0f}；"
                    f"需 ≥{PROMOTION['min_days']} 个交易日且 ≥{PROMOTION['min_trades']} 笔、收益不低于父版本、回撤不更差）；已停止模拟")
        record_id = f"{today}-{decision}-{sid}-v{version}"
        out.append({**base, "iteration_id": record_id, "decision": decision, "note": note})
        rs_store.save_iteration(record_id, day=today, strategy_id=sid, from_version=int(parent_version or 0),
                                to_version=version, attribution=base["attribution"], candidates=[],
                                guards=base["guards"], decision=decision, note=note)
        log.info("策略集实测晋升检查 %s v%s：%s", sid, version, decision)
    return out


# ---------------------------------------------------------------------------
# 后台任务与每日线程
# ---------------------------------------------------------------------------
_state: dict[str, Any] = {"running": False, "started_at": None, "finished_at": None, "phase": "",
                          "done": 0, "total": 0, "label": "", "error": None, "trigger": None,
                          "iterate": None, "results": [], "promotions": []}
_lock = threading.Lock()
_thread: threading.Thread | None = None
_stop_event = threading.Event()
_thread_lock = threading.Lock()


def run(strategy_ids: list[str] | None = None, *, trigger: str = "manual", iterate: bool = True,
        dataset: dict | None = None, days: list[str] | None = None) -> dict:
    """启动一轮迭代（单飞后台任务）。dataset/days 仅供测试注入。"""
    with _lock:
        if _state["running"]:
            raise ValueError("已有策略集迭代任务在运行")
        _state.update(running=True, started_at=datetime.now().isoformat(timespec="seconds"), finished_at=None,
                      phase="queued", done=0, total=0, label="", error=None, trigger=trigger,
                      iterate=iterate, results=[], promotions=[])
    thread = threading.Thread(target=_execute, name="rule-set-evolution-job", daemon=True,
                              kwargs=dict(strategy_ids=strategy_ids, trigger=trigger, iterate=iterate,
                                          dataset=dataset, days=days))
    thread.start()
    return status()


def _progress(done: int, total: int, label: str) -> None:
    _state["done"], _state["total"], _state["label"] = int(done), int(total), str(label)


def _execute(strategy_ids, trigger: str, iterate: bool, dataset, days) -> None:
    from . import strategy_set_presets as presets
    from .strategy_set_backtest import _closed_days
    from .strategy_set_data import build_dataset

    try:
        presets.ensure_presets()
        if dataset is None:
            days = _closed_days(WINDOW_DAYS)
            if not days:
                raise ValueError("本地没有已收盘的转债5分钟数据，请先在数据审查页回补")
            _state["phase"] = "loading"
            dataset, _info = build_dataset(days, max_codes=60, progress=_progress)
        else:
            if not days:
                days = sorted({str(d)[:10] for data in dataset.values() for d in data.frame["day"].unique()})
            days = [str(d)[:10] for d in days]
        if not dataset:
            raise ValueError("回放数据集为空：窗口内没有满足条件的转债")
        active = rs_store.active_versions()
        wanted = list(strategy_ids) if strategy_ids else [p.strategy_id for p in presets.PRESETS]
        _state.update(phase="iterating", done=0, total=len(wanted))
        for n, sid in enumerate(wanted):
            _state["label"] = sid
            try:
                strategy_set = rs_store.load_strategy_set(sid, active.get(sid))
                if strategy_set is None:
                    strategy_set = presets.preset(sid)
                version = int(active.get(sid) or rs_store.get_version(sid)["version"])
            except Exception as exc:
                _state["results"].append({"strategy_id": sid, "decision": "error", "note": str(exc)[:500]})
                continue
            try:
                _state["results"].append(iterate_strategy(dataset, days, strategy_set, version, days[-1],
                                                          trigger=trigger, iterate=iterate))
            except Exception as exc:
                log.exception("策略集迭代失败 strategy=%s", sid)
                _state["results"].append(_error_record(sid, version, days[-1], trigger, exc))
            finally:
                for data in dataset.values():
                    data.drop_signals()
            _state["done"] = n + 1
        _state["phase"] = "promotion"
        _state["promotions"] = promote_pending()
        _state["phase"] = "done"
    except Exception as exc:
        _state["phase"] = "failed"
        _state["error"] = str(exc)[:500]
        log.exception("策略集迭代任务失败")
    finally:
        _state["running"] = False
        _state["finished_at"] = datetime.now().isoformat(timespec="seconds")


def _error_record(sid: str, version: int, day: str, trigger: str, exc: Exception) -> dict[str, Any]:
    note = f"迭代异常：{str(exc)[:600]}"
    record = {"day": day, "strategy_id": sid, "from_version": int(version), "to_version": None,
              "attribution": {"trigger": trigger}, "candidates": [], "guards": guard_config(),
              "decision": "error", "note": note}
    try:
        rs_store.save_iteration(uuid.uuid4().hex[:12], day=day, strategy_id=sid, from_version=int(version),
                                to_version=None, attribution=record["attribution"], candidates=[],
                                guards=record["guards"], decision="error", note=note)
    except Exception:
        log.exception("迭代异常记录落库失败")
    return record


def _auto_done(today: str) -> bool:
    return any(item["day"] == today and (item.get("attribution") or {}).get("trigger") == "auto"
               for item in rs_store.list_iterations(limit=200))


def _loop() -> None:
    while not _stop_event.is_set():
        try:
            now = store._exchange_local_datetime()
            today = now.date().isoformat()
            due = (now.hour, now.minute) >= RUN_AT and store.is_trading_day(now.date())
            if due and not _state["running"] and not _auto_done(today):
                run(trigger="auto", iterate=True)
            # 到点之后每 30 分钟看一次（等上一轮结束后才可能补跑），其余时间每 10 分钟看一次
            if _stop_event.wait(1800 if due else 600):
                break
        except Exception:
            log.exception("策略集自动迭代线程异常")
            if _stop_event.wait(600):
                break


def start_thread() -> bool:
    """每日自动迭代线程（幂等）：交易日 15:20 之后跑一轮；服务重启后当天没跑过会补跑。"""
    global _thread
    with _thread_lock:
        if _thread is not None and _thread.is_alive():
            return False
        _stop_event.clear()
        _thread = threading.Thread(target=_loop, daemon=True, name="rule-set-evolution")
        _thread.start()
    log.info("策略集自动迭代线程已启动（交易日 %02d:%02d 复盘→调参→护栏→版本→实测晋升）", *RUN_AT)
    return True


def stop_thread(timeout: float = 10.0) -> bool:
    global _thread
    with _thread_lock:
        _stop_event.set()
        thread = _thread
    if thread is None:
        return True
    thread.join(max(0.0, float(timeout)))
    stopped = not thread.is_alive()
    if stopped:
        _thread = None
    return stopped


def status() -> dict:
    with _lock:
        out = dict(_state)
    thread = _thread
    out.update(thread_alive=bool(thread is not None and thread.is_alive()),
               run_at=f"{RUN_AT[0]:02d}:{RUN_AT[1]:02d}", guards=guard_config(), promotion=PROMOTION)
    return out


def wait(timeout: float = 900.0) -> dict:
    """测试/脚本用：阻塞等待任务结束。"""
    import time

    deadline = time.time() + timeout
    while time.time() < deadline and _state["running"]:
        time.sleep(0.05)
    return status()
