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


BLOCK_LABELS = {
    "gate": "创业板指门禁未放行", "time": "不在允许建仓时段",
    "cooldown": "刚卖出·冷却期内", "rounds": "已达单日回合上限",
    "risk": "风控拒绝（仓位/亏损上限/资金不足）",
    "unknown": "规则已触发但未成交（委托到期或其它限制）",
}
BUY_VALUE_COLUMNS = {
    "vol_ok": ("c15_vr", "vr5"), "momentum_up": ("vr5",),
    "breakout15": ("c15_vr", "c15_breakout_high"),
    "kdj_near_bottom": ("j15l", "k15l"), "stock_strong": ("stk_day_ret", "stk_ret3"),
    "above_ma": ("c15_ma20",), "recent_panic": ("c15_ret", "c15_vr"),
    "rs_setup": ("idx_day_ret", "day_ret"), "in_window": ("phase",),
    "time_ok": ("mod",), "gate_ok": ("idx_vr15",), "sync_trigger": ("idx_vr15",),
    "habit_window": ("pd_low_mod",),
}
SELL_REQUIREMENT_KEYS = ("kdj_top_turn", "macd_green", "break_prev_low")


@dataclass(frozen=True, slots=True)
class MissedBuySettings:
    last_entry_minute: int
    order_valid_minutes: int
    required_keys: tuple[Any, ...]
    condition_labels: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class MissedSellSettings:
    require_break_prev_low: bool = True
    condition_labels: Mapping[str, str] = field(default_factory=dict)


def _stamp(frame: pd.DataFrame, index: int) -> str:
    return pd.Timestamp(frame.at[index, "dt"]).strftime("%Y-%m-%d %H:%M:%S")


def _values_at(frame: pd.DataFrame, index: int, columns: tuple[str, ...]) -> dict[str, Any]:
    return {
        column: (_text(frame, index, column) if column == "phase" else _value(frame, index, column))
        for column in columns
    }


def _median(values: list[Any]) -> float | None:
    array = np.asarray([value for value in values if value is not None and np.isfinite(value)], dtype=float)
    return round(float(np.median(array)), 4) if len(array) else None


def _column_stats(samples: list[dict[str, Any]]) -> dict[str, Any]:
    from collections import Counter
    output: dict[str, Any] = {}
    for column in (samples[0] if samples else {}):
        values = [sample[column] for sample in samples if column in sample]
        if column == "phase":
            output["phase_dist"] = dict(Counter(str(value) for value in values))
        else:
            median = _median(values)
            if median is not None:
                output[column] = median
    return output


def _pools_from_events(events: list[dict[str, Any]]) -> dict[str, set[str]]:
    from collections import defaultdict
    pools: dict[str, set[str]] = defaultdict(set)
    for event in events:
        if event.get("event_type") == "pool":
            pools[str(event.get("day") or event["occurred_at"])[:10]].update(
                str(code) for code in (event.get("detail") or {}).get("codes") or []
            )
    return pools


def _requirement_notes(
    data: ReviewCodeData, stage: str, index: int
) -> tuple[list[str], list[str]]:
    """Read requirement explanations produced alongside point-in-time signals."""
    stage_notes = getattr(data, "requirement_notes", {}) or {}
    notes = stage_notes.get(stage, {})
    return notes.get(index, ([], []))


def detect_missed_buys(
    dataset: Mapping[str, ReviewCodeData],
    settings: MissedBuySettings,
    trades: list[dict[str, Any]],
    events: list[dict[str, Any]],
) -> dict[str, Any]:
    """V2 pure port of V1 same-day 12-bar missed-buy episode analysis."""
    from collections import Counter, defaultdict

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

    def occupied(code: str, stamp: pd.Timestamp) -> bool:
        if any(start <= stamp <= end for start, end in held.get(code, ())):
            return True
        return any(
            signal_at <= stamp <= signal_at + pd.Timedelta(minutes=settings.order_valid_minutes)
            for signal_at in buy_signals.get(code, ())
        )

    def block_category(code: str, stamp: pd.Timestamp) -> str:
        category = "unknown"
        for blocked_at, name in blocks.get(code, ()):
            if blocked_at > stamp:
                break
            if blocked_at.day != stamp.day:
                continue
            if any(blocked_at < signal_at <= stamp for signal_at in buy_signals.get(code, ())):
                break
            category = name
        return category

    def classify(code: str, data: ReviewCodeData, index: int, day_text: str) -> dict[str, Any]:
        frame = data.frame
        base = {
            "code": code, "name": data.name, "day": day_text, "at": _stamp(frame, index),
            "price": round(_value(frame, index, "close"), 4), "phase": _text(frame, index, "phase"),
            "node": f"{int(_value(frame, index, 'node_mod')) // 60:02d}:{int(_value(frame, index, 'node_mod')) % 60:02d}"
            if np.isfinite(_value(frame, index, "node_mod")) else "缺失",
        }
        if code not in pools.get(day_text, set()):
            return {**base, "status": "pool", "status_key": "pool",
                    "reason": "不在当日监控池内，规则没有扫描到它", "missed": []}
        signals = data.signals
        if bool(signals["t1"][index]):
            if not bool(signals["time_ok"][index]):
                category = "time"
            elif not bool(signals["gate_ok"][index]):
                category = "gate"
            else:
                category = block_category(code, pd.Timestamp(frame.at[index, "dt"]))
            return {
                **base, "status": "blocked", "status_key": f"blocked:{category}",
                "category": category, "reason": BLOCK_LABELS.get(category, category), "missed": [],
            }
        _met, missed = _requirement_notes(data, "t1", index)
        failed: dict[str, dict[str, Any]] = {}
        for item in settings.required_keys:
            options = item if isinstance(item, tuple) else (item,)
            if not any(bool(signals[key][index]) for key in options):
                for key in options:
                    failed[key] = _values_at(frame, index, BUY_VALUE_COLUMNS.get(key, ()))
        return {
            **base, "status": "uncovered", "status_key": "uncovered", "reason": "规则未覆盖",
            "missed": missed, "_failed": failed,
        }

    in_pool: list[dict[str, Any]] = []
    outside: list[dict[str, Any]] = []
    by_status: Counter = Counter()
    by_condition: dict[str, dict[str, Any]] = {}
    captured = 0
    for data in dataset.values():
        frame = data.frame
        day_values = frame["day"].to_numpy()
        closes = frame["close"].to_numpy(dtype=float)
        minutes = frame["mod"].to_numpy(dtype=float)
        for day in pd.unique(day_values):
            day_indices = np.flatnonzero(day_values == day)
            count = len(day_indices)
            if count < 3:
                continue
            forward = (
                pd.Series(closes[day_indices]).shift(-1)[::-1]
                .rolling(HORIZON_BARS, min_periods=1).max()[::-1].to_numpy(dtype=float)
            )
            with np.errstate(divide="ignore", invalid="ignore"):
                gains = forward / closes[day_indices] - 1
            day_text = str(pd.Timestamp(day).date())
            cursor = 0
            while cursor < count - 1:
                if not (np.isfinite(gains[cursor]) and gains[cursor] >= SWING_PCT
                        and minutes[day_indices[cursor]] <= settings.last_entry_minute):
                    cursor += 1
                    continue
                first = cursor
                while cursor + 1 < count - 1 and np.isfinite(gains[cursor + 1]) and gains[cursor + 1] >= SWING_PCT:
                    cursor += 1
                index = int(day_indices[first])
                stamp = pd.Timestamp(frame.at[index, "dt"])
                if occupied(data.code, stamp):
                    captured += 1
                else:
                    episode = {**classify(data.code, data, index, day_text),
                               "gain": round(float(gains[first]), 6)}
                    (outside if episode["status"] == "pool" else in_pool).append(episode)
                    if episode["status"] != "pool":
                        by_status[episode["status_key"]] += 1
                        for key, values in episode.pop("_failed", {}).items():
                            row = by_condition.setdefault(
                                key, {"key": key, "label": settings.condition_labels.get(key, key),
                                      "count": 0, "only_missing": 0, "values": []},
                            )
                            row["count"] += 1
                            if len(episode["missed"]) == 1:
                                row["only_missing"] += 1
                            row["values"].append(values)
                cursor += 1

    in_pool.sort(key=lambda item: -item["gain"])
    outside.sort(key=lambda item: -item["gain"])
    blocked = [
        {"category": category, "label": label, "count": by_status[f"blocked:{category}"]}
        for category, label in BLOCK_LABELS.items() if by_status[f"blocked:{category}"]
    ]
    conditions = [
        {"key": row["key"], "label": row["label"], "count": row["count"],
         "only_missing": row["only_missing"], "samples": _column_stats(row["values"])}
        for row in by_condition.values()
    ]
    conditions.sort(key=lambda row: (-row["only_missing"], -row["count"]))
    marks = [
        {"code": item["code"], "day": item["day"], "at": item["at"], "price": item["price"],
         "kind": f"missed_buy_{item['status']}",
         "text": f"应买未买·{('不在当日监控池' if item['status'] == 'pool' else item.get('reason', item['status']))} +{item['gain']:.2%}"}
        for item in in_pool[:0]
    ]
    # Only in-pool opportunities are chart marks, matching the V1 contract.
    marks = [
        {"code": item["code"], "day": item["day"], "at": item["at"], "price": item["price"],
         "kind": f"missed_buy_{item['status']}",
         "text": f"应买未买·{('创业板指门禁未放行' if item['status'] == 'blocked' and item.get('category') == 'gate' else item.get('reason', '规则未覆盖'))} +{item['gain']:.2%}"}
        for item in in_pool[:1500]
    ]
    return _clean({
        "swing_pct": SWING_PCT, "horizon_bars": HORIZON_BARS,
        "episodes": captured + len(in_pool) + len(outside), "captured": captured,
        "in_pool": len(in_pool), "avg_gain": _mean([item["gain"] for item in in_pool]),
        "blocked": {"count": sum(row["count"] for row in blocked), "by_category": blocked},
        "uncovered": {"count": by_status["uncovered"], "by_condition": conditions},
        "pool": {"count": len(outside), "avg_gain": _mean([item["gain"] for item in outside]),
                 "items": outside[:20]},
        "items": in_pool[:MAX_ITEMS], "marks": marks,
    })


def _closest(frame: pd.DataFrame, key: str, zone: list[int]) -> dict[str, Any]:
    if key == "kdj_top_turn":
        falling = [index for index in zone if _value(frame, index, "j15l") < _value(frame, index, "j15l_prev")]
        best = max(falling or zone, key=lambda index: _value(frame, index, "j15l"))
        return {
            "j15l": _value(frame, best, "j15l"), "j15l_prev": _value(frame, best, "j15l_prev"),
            "k15l": _value(frame, best, "k15l"), "d15l": _value(frame, best, "d15l"),
            "falling_bars": float(len(falling)),
        }
    if key == "macd_green":
        best = min(zone, key=lambda index: _value(frame, index, "hist"))
        return {"hist": _value(frame, best, "hist"), "hist_prev5": _value(frame, best, "hist_prev5")}
    best = min(zone, key=lambda index: _value(frame, index, "close") - _value(frame, index, "prev_low5"))
    close, low = _value(frame, best, "close"), _value(frame, best, "prev_low5")
    return {"close": close, "prev_low5": low, "gap": close / low - 1 if low > 0 else float("nan")}


def _take_profit_estimate(frame: pd.DataFrame, trade: dict[str, Any], peak: int) -> dict[str, Any]:
    entry = float(trade["entry_price"])
    if peak + 1 >= len(frame) or frame.at[peak + 1, "day"] != frame.at[peak, "day"]:
        return {"tp_price": None, "tp_ret": None}
    price = _value(frame, peak + 1, "open")
    return {"tp_price": round(price, 4), "tp_ret": round(price / entry - 1, 6) if entry and np.isfinite(price) else None}


def detect_missed_sells(
    dataset: Mapping[str, ReviewCodeData],
    settings: MissedSellSettings,
    trades: list[dict[str, Any]],
) -> dict[str, Any]:
    """V2 pure port of V1 two-pass missed-sell and near-peak blocker analysis."""
    items: list[dict[str, Any]] = []
    by_key: dict[str, dict[str, Any]] = {}
    too_fast = late_fill = 0
    keys = SELL_REQUIREMENT_KEYS if settings.require_break_prev_low else SELL_REQUIREMENT_KEYS[:2]
    for trade in trades:
        max_gain = trade.get("max_gain")
        actual_return = float(trade.get("ret") or 0.0)
        if max_gain is None or float(max_gain) < SWING_PCT or float(max_gain) - actual_return < SELL_GAP_PCT:
            continue
        data = dataset.get(str(trade["code"]))
        if data is None:
            continue
        frame = data.frame
        hold = _hold_indices(frame, trade["entry_at"], trade["exit_at"])
        closes = frame["close"].to_numpy(dtype=float)
        position = int(np.argmax(closes[hold]))
        peak = int(hold[position])
        peak_price = float(closes[peak])
        close_gain = peak_price / float(trade["entry_price"]) - 1
        if close_gain < SWING_PCT:
            continue
        item = {
            "trade_id": trade["trade_id"], "code": trade["code"], "name": data.name,
            "day": trade.get("day"), "entry_at": trade["entry_at"], "exit_at": trade["exit_at"],
            "peak_at": _stamp(frame, peak), "peak_price": round(peak_price, 4),
            "exit_price": trade["exit_price"], "max_gain": round(close_gain, 6), "ret": actual_return,
            "gap": round(close_gain - actual_return, 6),
            "notional": round(float(trade["entry_price"]) * float(trade["quantity"]), 2),
            **_take_profit_estimate(frame, trade, peak),
        }
        zone: list[int] = []
        for index in hold[position + 1: position + 1 + NEAR_BARS]:
            if closes[index] < peak_price * (1 - NEAR_PCT):
                break
            zone.append(int(index))
        if not zone:
            too_fast += 1
            items.append({
                **item, "zone_bars": 0, "blocking": [], "unmet": [],
                "note": "最高点后立刻跌出顶部区域，拐点确认前来不及卖出",
            })
            continue
        signals = data.signals
        blocking: dict[str, dict[str, Any]] = {}
        for requirement in keys:
            options = requirement if isinstance(requirement, tuple) else (requirement,)
            if not any(bool(signals[key][index]) for index in zone for key in options):
                blocking[requirement] = _closest(frame, requirement, zone)
        _met, missed = _requirement_notes(data, "sell", zone[0])
        if not blocking:
            late_fill += 1
        for key, values in blocking.items():
            row = by_key.setdefault(
                key, {"key": key, "label": settings.condition_labels.get(key, key), "count": 0, "values": []},
            )
            row["count"] += 1
            row["values"].append(values)
        items.append({
            **item, "zone_at": _stamp(frame, zone[0]), "zone_bars": len(zone),
            "blocking": list(blocking),
            "blocking_labels": [settings.condition_labels.get(key, key) for key in blocking],
            "blocking_values": blocking, "unmet": missed,
            "note": "" if blocking else "顶部区域内规则卖点成立，但实际离场更晚或成交更差（委托未成交/其它条件先行）",
        })
    items.sort(key=lambda item: -item["gap"])
    conditions = [
        {"key": row["key"], "label": row["label"], "count": row["count"], **_column_stats(row["values"])}
        for row in by_key.values()
    ]
    conditions.sort(key=lambda row: -row["count"])
    marks = [
        {"code": item["code"], "day": item["day"], "at": item["peak_at"], "price": item["peak_price"],
         "kind": "missed_sell_peak",
         "text": f"应卖未卖·最高浮盈+{item['max_gain']:.2%} 实际{item['ret']:+.2%}"}
        for item in items[:1500]
    ]
    return _clean({
        "count": len(items), "avg_gap": _mean([item["gap"] for item in items]),
        "gain_left": round(sum(item["gap"] * item["notional"] for item in items), 2),
        "too_fast": too_fast, "late_fill": late_fill,
        "avg_tp_ret": _mean([item["tp_ret"] for item in items if item.get("tp_ret") is not None]),
        "tp_gain": round(sum(
            (item["tp_ret"] - item["ret"]) * item["notional"] for item in items
            if item.get("tp_ret") is not None and item["tp_ret"] > item["ret"]
        ), 2),
        "by_condition": conditions, "items": items[:MAX_ITEMS], "marks": marks,
    })
