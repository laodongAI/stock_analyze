"""Pure V2 review calculators.

Inputs are immutable market frames plus already-evaluated strategy signals. This
module deliberately does not import V1 StrategySet, CodeData, rule evaluators,
repositories, or execution services. Adapters may prepare these inputs, while
the attribution algorithm remains owned by V2.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Mapping

import numpy as np
import pandas as pd


SWING_PCT = 0.008
SELL_GAP_PCT = 0.005
NEAR_PCT = 0.005
NEAR_BARS = 6
MAX_ITEMS = 60
BAR_MINUTES = 5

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
EXIT_LABELS = {
    "stop_loss": "止损", "take_profit": "止盈", "force_exit": "尾盘强平",
    "rule_sell": "规则卖点", "index_green": "指数转绿离场",
    "habit_late": "习惯·尾盘杀跌提前离场", "habit_morning": "习惯·高点时段落袋",
    "max_hold": "最长持有到期", "other": "其他",
}


@dataclass(frozen=True, slots=True)
class ReviewCodeData:
    code: str
    name: str
    frame: pd.DataFrame
    signals: Mapping[str, np.ndarray]


@dataclass(frozen=True, slots=True)
class LossReviewSettings:
    entry_style: str
    vol_ratio_min: float


def _value(frame: pd.DataFrame, index: int, column: str) -> float:
    try:
        value = float(frame.at[index, column])
    except (TypeError, ValueError, KeyError):
        return float("nan")
    return value if np.isfinite(value) else float("nan")


def _text(frame: pd.DataFrame, index: int, column: str) -> str:
    try:
        value = frame.at[index, column]
    except KeyError:
        return ""
    if value is None or (isinstance(value, float) and not np.isfinite(value)):
        return ""
    return str(value)


def _exit_kind(trade: Mapping[str, Any]) -> str:
    kind = str(trade.get("exit_kind") or "")
    if kind:
        return kind
    reason = str(trade.get("exit_reason") or "")
    for prefix, key in (
        ("止损", "stop_loss"), ("止盈", "take_profit"), ("尾盘强平", "force_exit"),
        ("已达最长持有", "max_hold"), ("前一日尾盘杀跌", "habit_late"),
        ("前一日高点", "habit_morning"),
    ):
        if reason.startswith(prefix):
            return key
    if "三条件同时成立" in reason:
        return "rule_sell"
    if "创业板指15分钟MACD转入绿区" in reason:
        return "index_green"
    return "other"


def _hold_indices(frame: pd.DataFrame, entry_at: str, exit_at: str) -> np.ndarray:
    timestamps = pd.to_datetime(frame["dt"]).to_numpy()
    start = pd.Timestamp(entry_at).to_datetime64()
    end = (pd.Timestamp(exit_at) - pd.Timedelta(minutes=BAR_MINUTES)).to_datetime64()
    indices = np.flatnonzero((timestamps >= start) & (timestamps <= end))
    if len(indices):
        return indices
    return np.array([max(0, int(np.searchsorted(timestamps, start)) - 1)])


def _entry_index(data: ReviewCodeData, trade: Mapping[str, Any]) -> int | None:
    stages = trade.get("stages") or []
    stamp = stages[0].get("signal_at") if stages else None
    if not stamp:
        stamp = (pd.Timestamp(trade["entry_at"]) - pd.Timedelta(minutes=BAR_MINUTES)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
    timestamps = pd.to_datetime(data.frame["dt"]).to_numpy()
    target = pd.Timestamp(stamp).to_datetime64()
    position = int(np.searchsorted(timestamps, target))
    if position < len(timestamps) and timestamps[position] == target:
        return position
    return None


def _clean(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating, float)):
        return float(value) if np.isfinite(value) else None
    if isinstance(value, np.ndarray):
        return [_clean(item) for item in value.tolist()]
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    return value


def classify_losses(
    dataset: Mapping[str, ReviewCodeData],
    settings: LossReviewSettings,
    trades: list[dict[str, Any]],
) -> dict[str, Any]:
    """V2 port of the V1 ordered multi-cause loss attribution algorithm."""
    stats: dict[str, dict[str, Any]] = {}
    items: list[dict[str, Any]] = []

    def hit(key: str, pnl: float, ret: float, primary: bool) -> None:
        row = stats.setdefault(key, {
            "cause": key, "label": LOSS_CAUSES.get(key, key), "trades": 0,
            "primary": 0, "pnl": 0.0, "ret": 0.0,
        })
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
        kind = _exit_kind(trade)
        if data is None:
            causes.append("other")
            notes.append("本地没有该券的决策帧，无法逐条归因")
        else:
            frame = data.frame
            signals = data.signals
            hold = _hold_indices(frame, trade["entry_at"], trade["exit_at"])
            entry_index = _entry_index(data, trade)
            regime = frame["idx_regime15"].to_numpy(dtype=object)
            if kind == "index_green" or any(regime[index] == "green" for index in hold):
                causes.append("index_green")
                if kind != "index_green":
                    notes.append("持有期内创业板指15分钟MACD曾转入绿区，但离场由其它条件触发")
            if kind == "force_exit":
                causes.append("force_exit")
            if entry_index is not None:
                lows = np.array([_value(frame, int(index), "low") for index in hold], dtype=float)
                if settings.entry_style in ("kdj_node", "intraday_habit") and not signals["kdj_at_bottom"][entry_index]:
                    j0 = _value(frame, entry_index, "j15l")
                    j_low = np.nanmin([_value(frame, int(index), "j15l") for index in hold]) if len(hold) else j0
                    if np.isfinite(j0) and j_low < j0:
                        causes.append("kdj_not_bottom")
                        notes.append(
                            f"入场时J={j0:.1f}（下行减速即试探），持有期J继续降到"
                            f"{np.nanmin([j0, j_low]):.1f}，未真正见底"
                        )
                if _text(frame, entry_index, "phase") == "PRE" and _value(frame, entry_index, "f15_bars") > 0:
                    notes.append("节点前5分钟以形成中的15分钟KDJ试探建仓")
                vr = np.array([_value(frame, int(index), "vr5") for index in hold], dtype=float)
                peak_vr = float(np.nanmax(vr)) if np.isfinite(vr).any() else np.nan
                if not peak_vr >= settings.vol_ratio_min:
                    causes.append("no_volume")
                    notes.append(f"持有期5分钟量比最高{peak_vr:.2f}，未达到放量门槛{settings.vol_ratio_min:.2f}")
                stk3, stkd, stk15 = (
                    _value(frame, entry_index, column)
                    for column in ("stk_ret3", "stk_day_ret", "stk_hist15")
                )
                if np.isfinite(stk3) and np.isfinite(stkd):
                    if (stk3 <= 0 or stkd <= 0) and not stk15 > 0:
                        causes.append("stock_weak")
                        notes.append(f"入场时正股当日{stkd:+.2%}、近15分钟{stk3:+.2%}")
                else:
                    notes.append("正股5分钟数据缺失，无法判断正股强弱")
                level = _value(frame, entry_index, "c15_breakout_high")
                if settings.entry_style == "ma_breakout" and np.isfinite(level) and (lows < level).any():
                    causes.append("fake_breakout")
                level = _value(frame, entry_index, "c15_low_prev")
                if settings.entry_style == "relative_strength" and np.isfinite(level) and (lows < level).any():
                    causes.append("support_failed")
                if settings.entry_style == "growth_sync" and not ({"index_green", "stock_weak"} & set(causes)):
                    causes.append("stock_weak")
                    notes.append("创业板进入红区后正股并未联动走强")
            max_gain = trade.get("max_gain")
            if max_gain is not None and float(max_gain) >= SWING_PCT and float(max_gain) - ret >= SELL_GAP_PCT:
                causes.append("missed_sell")
            if not causes:
                causes.append({"stop_loss": "no_rebound", "max_hold": "range_exit"}.get(kind, "other"))
        for position, cause in enumerate(causes):
            hit(cause, pnl, ret, position == 0)
        items.append({
            "trade_id": trade["trade_id"], "code": code, "name": data.name if data else "",
            "day": trade.get("day"), "entry_at": trade["entry_at"], "exit_at": trade["exit_at"],
            "ret": ret, "pnl": pnl, "exit_kind": kind, "exit_label": EXIT_LABELS.get(kind, kind),
            "max_gain": trade.get("max_gain"), "causes": causes,
            "cause_labels": [LOSS_CAUSES.get(cause, cause) for cause in causes], "notes": notes,
            "stages": [
                {"stage": stage.get("stage"), "at": stage.get("at"), "price": stage.get("price")}
                for stage in (trade.get("stages") or [])
            ],
        })
    items.sort(key=lambda item: item["pnl"])
    causes = sorted(stats.values(), key=lambda row: (row["pnl"], -row["trades"]))
    for row in causes:
        row["pnl"] = round(row["pnl"], 2)
        row["avg_ret"] = round(row["ret"] / row["trades"], 6) if row["trades"] else 0.0
        row.pop("ret")
    losses = [trade for trade in trades if float(trade.get("pnl") or 0.0) < 0]
    return _clean({
        "trades": len(losses),
        "pnl": round(sum(float(trade["pnl"]) for trade in losses), 2),
        "causes": causes,
        "items": items[:MAX_ITEMS],
    })
