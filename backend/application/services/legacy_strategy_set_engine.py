# -*- coding: utf-8 -*-
"""策略集引擎：回放与实时模拟共用同一套决策、账本、成交与风控。

- CodeData：单只转债的决策帧 + 成交Bar + 信号缓存；
- Session：单个策略集版本的账本与决策循环（纯内存 + 可选落库回调 sink）；
- replay()：按历史5分钟Bar逐时点回放（回测）。

时间约定：决策点 t 是5分钟Bar的结束时刻，决策只用 dt<=t 的数据；
成交只发生在"信号之后开始、且已经走完"的Bar的开盘价（参与率上限、滑点、费用）。

红线：只写 rs_* 模拟账本；本模块不 import trading/em_client，不向任何真实账户发送委托。
"""
from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np
import pandas as pd

from domains.strategy import legacy_strategy_set_rules as rules
from stock_analysis.backtest import compute_metrics
from stock_analysis.config import BOND_COST
from domains.strategy.paper_execution import calculate_bar_fill, calculate_risk_limited_target_quantity, validate_bond_price_band
from domains.strategy.legacy_strategy_set import StrategySet
from domains.strategy.sell_policy import MacdSellPolicy, evaluate_macd_exit, macd_exit_snapshot
from application.serialization import clean_json

PAPER_ONLY = True
BARS_PER_YEAR = 48 * 242
_STAGE_KEYS = ("t1", "t2", "t3")
_RISK_TOLERANCE = 0.02   # 仓位比例容差：已成交比例距目标不到2%视为该批已完成


@dataclass
class CodeData:
    """单只转债回放/模拟所需的全部数据。"""

    code: str
    frame: pd.DataFrame
    listing_date: str | None = None
    status: str | None = None
    name: str = ""
    stock_code: str | None = None
    bar_minutes: int = rules.BAR_MINUTES
    exec_bars: pd.DataFrame | None = None      # 成交Bar；None 表示用决策帧自带的5分钟Bar
    volume_meta: dict[str, str] | None = None  # 决策帧Bar的成交量口径元数据
    _signals: dict[str, dict[str, np.ndarray]] = field(default_factory=dict, repr=False)
    _row_at: dict[pd.Timestamp, int] | None = field(default=None, repr=False)

    def signals(self, params: rules.RuleParams) -> dict[str, np.ndarray]:
        key = params.digest()
        cached = self._signals.get(key)
        if cached is None:
            cached = rules.rule_signals(self.frame, params)
            self._signals[key] = cached
        return cached

    def drop_signals(self) -> None:
        """清空信号缓存（自动迭代一轮评估几十个候选后释放内存）。"""
        self._signals.clear()

    def row_at(self, t: pd.Timestamp) -> int | None:
        if self._row_at is None:
            self._row_at = {stamp: i for i, stamp in enumerate(self.frame["dt"])}
        return self._row_at.get(pd.Timestamp(t))

    def prev_close(self, day: pd.Timestamp) -> float | None:
        """上一交易日收盘价：优先取决策帧，缺失时从成交Bar里回推。"""
        day = pd.Timestamp(day).normalize()
        if len(self.frame):
            rows = self.frame[self.frame["day"] == day]
            if len(rows):
                value = rows["prev_day_close"].iloc[-1]
                if pd.notna(value) and value > 0:
                    return float(value)
        if self.exec_bars is not None and len(self.exec_bars):
            stamps = pd.to_datetime(self.exec_bars["datetime"])
            prior = stamps[stamps < day]
            if prior.empty:
                return None
            value = self.exec_bars.loc[stamps == prior.max(), "close"].iloc[-1]
            return float(value) if pd.notna(value) and value > 0 else None
        return None

    def bar(self, t: pd.Timestamp) -> dict[str, Any] | None:
        """时刻 t 结束的成交Bar（来自成交Bar帧或决策帧）。"""
        t = pd.Timestamp(t)
        if self.exec_bars is not None:
            hit = self.exec_bars[self.exec_bars["datetime"] == t]
            if hit.empty:
                return None
            row = hit.iloc[-1]
        else:
            i = self.row_at(t)
            if i is None:
                return None
            row = self.frame.iloc[i]
        meta = self.volume_meta or {}
        return {
            "bar_start": t - pd.Timedelta(minutes=self.bar_minutes), "bar_end": t,
            "open": float(row["open"]), "high": float(row["high"]), "low": float(row["low"]),
            "close": float(row["close"]), "volume": float(row["volume"]),
            "volume_source": row.get("volume_source", meta.get("volume_source")),
            "volume_unit": row.get("volume_unit", meta.get("volume_unit")),
            "volume_mode": row.get("volume_mode", meta.get("volume_mode")),
            "volume_period": row.get("volume_period", meta.get("volume_period")),
        }

    def exec_ends(self, start_exclusive: pd.Timestamp, end_inclusive: pd.Timestamp) -> list[pd.Timestamp]:
        """结束时刻落在 (start_exclusive, end_inclusive] 内的成交Bar（已按时间排序）。"""
        stamps = (self.exec_bars["datetime"] if self.exec_bars is not None else self.frame["dt"]
                  ).to_numpy(dtype="datetime64[ns]")
        lo = np.searchsorted(stamps, pd.Timestamp(start_exclusive).to_datetime64(), side="right")
        hi = np.searchsorted(stamps, pd.Timestamp(end_inclusive).to_datetime64(), side="right")
        return [pd.Timestamp(x) for x in stamps[lo:hi]]


@dataclass
class Position:
    code: str
    trade_id: str
    quantity: int = 0
    amount: float = 0.0          # 当前持仓的成本金额（部分卖出时按均价结转）
    entry_fee: float = 0.0
    total_entered: int = 0
    total_entry_cost: float = 0.0
    total_entry_fee: float = 0.0
    realized: float = 0.0
    exit_fee: float = 0.0
    exit_amount: float = 0.0
    exit_quantity: int = 0
    first_fill_at: str | None = None
    signal_at: str | None = None
    stage_index: int = 0
    peak_close: float = 0.0
    bars_held: int = 0
    rounds: int = 1
    entry_reasons: list[dict[str, Any]] = field(default_factory=list)
    opened_day: str = ""
    last_price: float = 0.0
    macd_first_exit_done: bool = False
    macd_peak_after_first_exit: float = 0.0

    @property
    def avg_price(self) -> float:
        return self.amount / self.quantity if self.quantity else 0.0

    @property
    def avg_entry_price(self) -> float:
        return self.total_entry_cost / self.total_entered if self.total_entered else 0.0


@dataclass
class Order:
    order_id: str
    code: str
    side: str
    stage: str
    quantity: int
    signal_at: pd.Timestamp
    expires_at: pd.Timestamp
    trade_id: str
    reason: str = ""
    filled: int = 0
    fee: float = 0.0
    amount: float = 0.0
    detail: dict[str, Any] = field(default_factory=dict)
    status: str = "pending"
    last_no_fill: str = ""

    @property
    def remaining(self) -> int:
        return max(0, int(self.quantity) - int(self.filled))

    def to_record(self, strategy_id: str, version: int) -> dict[str, Any]:
        return {"order_id": self.order_id, "strategy_id": strategy_id, "version": version,
                "code": self.code, "side": self.side, "stage": self.stage, "quantity": self.quantity,
                "filled": self.filled, "signal_at": _iso(self.signal_at),
                "expires_at": _iso(self.expires_at), "status": self.status, "reason": self.reason,
                "detail": clean_json(self.detail), "trade_id": self.trade_id,
                "created_at": _iso(self.signal_at)}


def _iso(value: Any) -> str:
    if value is None:
        return ""
    return pd.Timestamp(value).strftime("%Y-%m-%d %H:%M:%S")


def _uid(*parts: Any) -> str:
    """确定性ID：同一(来源,策略,券,方向,信号时刻)在任何进程里都得到同一个ID。

    回放结果因此可逐字节复现；实时模拟重启重放同一时点也不会重复记账。
    """
    return uuid.uuid5(uuid.NAMESPACE_URL, "rs:" + "|".join(str(p) for p in parts)).hex


def _hhmm_minutes(value: int) -> int:
    return int(value) // 100 * 60 + int(value) % 100


def _in_session(bar_start: pd.Timestamp, bar_end: pd.Timestamp) -> bool:
    s = bar_start.hour * 60 + bar_start.minute
    e = bar_end.hour * 60 + bar_end.minute
    return (570 <= s and e <= 690) or (780 <= s and e <= 900)


class Session:
    """单个策略集版本的账本 + 决策循环。回放与实时模拟共用，行为完全一致。"""

    def __init__(self, strategy_set: StrategySet, version: int, *, source: str,
                 sink: Callable[[str, dict[str, Any]], None] | None = None,
                 cost_scale: float = 1.0, sell_policy: MacdSellPolicy | None = None):
        self.strategy_set = strategy_set
        self.rules: rules.RuleParams = strategy_set.rules
        self.rules.validate()
        self.account = strategy_set.account
        self.sell_policy = sell_policy
        if self.sell_policy is not None:
            self.sell_policy.validate()
        # 成本倍数：1=正常；>1 用于过拟合护栏的"成本翻倍"压力回放（只影响本会话，线程安全）
        self.cost_scale = float(cost_scale)
        self.strategy_id = strategy_set.strategy_id
        self.version = int(version)
        self.source = source
        self.sink = sink
        self.cash = float(self.account.initial_cash)
        self.positions: dict[str, Position] = {}
        self.pending: dict[str, Order] = {}
        self.rounds_today: dict[str, int] = defaultdict(int)
        self.daily_realized = 0.0
        self.day: pd.Timestamp | None = None
        self.pool: list[str] = []
        self.slot_no = 0
        self.exit_slot: dict[str, int] = defaultdict(lambda: -10 ** 9)
        self.last_block: dict[str, str] = {}
        self.last_bar: dict[str, pd.Timestamp] = {}
        self.last_price: dict[str, float] = {}
        # 事件/成交明细只保留最近一段供界面与复盘读取；累计数单独计数（实时线程长期运行不涨内存）
        self.events: list[dict[str, Any]] = []
        self.event_counts: dict[str, int] = defaultdict(int)
        self.fills: list[dict[str, Any]] = []
        self.fill_count = 0
        self.fee_total = 0.0
        self.trades: list[dict[str, Any]] = []
        self.equity: list[dict[str, Any]] = []
        self.daily: dict[str, dict[str, float]] = {}

    # ---------------- 记录 ----------------
    def _emit(self, event_type: str, code: str | None, at: pd.Timestamp, **fields: Any) -> dict[str, Any]:
        record = {"event_type": event_type, "strategy_id": self.strategy_id, "version": self.version,
                  "source": self.source, "code": code, "occurred_at": _iso(at),
                  "day": _iso(pd.Timestamp(at))[:10], **clean_json(fields)}
        self.events.append(record)
        self.event_counts[event_type] += 1
        if len(self.events) > 5000:
            del self.events[:2500]
        if self.sink:
            self.sink("event", record)
        return record

    def _block(self, code: str, at: pd.Timestamp, stage: str, category: str, reason: str,
               detail: dict[str, Any] | None = None) -> None:
        """"应买未买"类事件：同一券同一拦截原因只在状态变化时记一次。"""
        key = f"{stage}|{category}"
        if self.last_block.get(code) == key:
            return
        self.last_block[code] = key
        self._emit("blocked", code, at, side="BUY", stage=stage, category=category, reason=reason,
                   detail=detail or {})

    def _persist(self, kind: str, record: dict[str, Any]) -> None:
        if self.sink:
            self.sink(kind, record)

    def _persist_order(self, order: Order, at: pd.Timestamp) -> None:
        record = order.to_record(self.strategy_id, self.version)
        record["event_at"] = _iso(at)
        self._persist("order", record)

    # ---------------- 日/池 ----------------
    def restore(self, *, cash: float | None = None, positions: list[dict[str, Any]] = (),
                orders: list[dict[str, Any]] = (), rounds: dict[str, int] | None = None,
                daily_realized: float = 0.0, at: pd.Timestamp | None = None) -> None:
        """从落库记录恢复账本（实时模拟重启后继续管理已有持仓与在途委托）。"""
        # 先切到当天（start_day 会清空当日计数），再恢复当日的回合数与已实现盈亏
        if at is not None:
            self.start_day(pd.Timestamp(at))
        if cash is not None:
            self.cash = float(cash)
        self.daily_realized = float(daily_realized or 0.0)
        for row in positions:
            pos = Position(
                code=str(row["code"]), trade_id=str(row["trade_id"]), quantity=int(row["quantity"]),
                amount=float(row["amount"]), entry_fee=float(row["entry_fee"]),
                total_entered=int(row.get("total_entered") or row["quantity"]),
                total_entry_cost=float(row.get("total_entry_cost") or row["amount"]),
                total_entry_fee=float(row.get("total_entry_fee") or row.get("entry_fee") or 0),
                realized=float(row.get("realized") or 0), exit_fee=float(row.get("exit_fee") or 0),
                exit_amount=float(row.get("exit_amount") or 0), exit_quantity=int(row.get("exit_quantity") or 0),
                first_fill_at=row.get("first_fill_at"), signal_at=row.get("signal_at"),
                stage_index=int(row.get("stage_index") or 0), peak_close=float(row.get("peak_close") or 0.0),
                bars_held=int(row.get("bars_held") or 0), entry_reasons=list(row.get("entry_reasons") or []),
                opened_day=row.get("opened_day") or "",
                macd_first_exit_done=bool(row.get("macd_first_exit_done", False)),
                macd_peak_after_first_exit=float(row.get("macd_peak_after_first_exit") or 0.0))
            pos.last_price = float(row.get("last_price") or 0)
            if pos.quantity > 0:
                self.positions[pos.code] = pos
        lot = self.account.lot_size
        for row in orders:
            order = Order(
                order_id=str(row["order_id"]), code=str(row["code"]), side=str(row["side"]),
                stage=str(row.get("stage") or ""), quantity=int(row["quantity"]),
                signal_at=pd.Timestamp(row["signal_at"]), expires_at=pd.Timestamp(row["expires_at"]),
                trade_id=str(row.get("trade_id") or ""), reason=str(row.get("reason") or ""),
                filled=int(row.get("filled") or 0), detail=dict(row.get("detail") or {}),
                status=str(row.get("status") or "pending"))
            if order.status == "pending" and order.remaining >= lot:
                self.pending[order.code] = order
        self.rounds_today = defaultdict(int, {str(k): int(v) for k, v in (rounds or {}).items()})

    def start_day(self, day: pd.Timestamp) -> bool:
        day = pd.Timestamp(day).normalize()
        if self.day == day:
            return False
        self.day = day
        self.rounds_today = defaultdict(int)
        self.daily_realized = 0.0
        self.last_block = {}
        self.daily.setdefault(_iso(day), {"realized": 0.0})
        return True

    def set_pool(self, codes: list[str], at: pd.Timestamp, detail: dict[str, Any] | None = None) -> None:
        self.pool = [str(c) for c in codes]
        self._emit("pool", None, at, detail={"codes": self.pool, **(detail or {})})

    # ---------------- 成交 ----------------
    def on_exec_bar(self, data: CodeData, bar: dict[str, Any], now: pd.Timestamp) -> dict[str, Any] | None:
        """用一根已走完的成交Bar尝试撮合该券的 pending 委托；返回成交记录或None。"""
        code = data.code
        order = self.pending.get(code)
        bar_end = pd.Timestamp(bar["bar_end"])
        if order is None or bar_end > pd.Timestamp(now):
            return None
        if pd.Timestamp(bar["bar_start"]) < order.signal_at:
            return None                      # 只用信号之后开始的Bar
        if bar_end <= self.last_bar.get(code, pd.Timestamp.min):
            return None                      # 该Bar已处理过
        self.last_bar[code] = bar_end
        remaining = order.remaining
        if remaining < self.account.lot_size:
            self._finish_order(order, "filled", bar_end)
            return None
        if not _in_session(pd.Timestamp(bar["bar_start"]), bar_end):
            return None
        previous_close = data.prev_close(bar_end.normalize())
        band = validate_bond_price_band(bar, bar["bar_start"], previous_close,
                                        data.listing_date, data.status)
        if not band["eligible"]:
            self._no_fill(order, data, bar, band["reason"])
            return None
        calc = calculate_bar_fill(
            bar, remaining, side=order.side, max_participation=self.account.max_participation,
            commission=float(BOND_COST.commission) * self.cost_scale,
            min_commission=float(BOND_COST.min_commission) * self.cost_scale,
            slippage=float(BOND_COST.slippage) * self.cost_scale, lot_size=self.account.lot_size,
            expected_period=str(data.bar_minutes))
        if not calc["eligible"]:
            self._no_fill(order, data, bar, calc["reason"])
            return None
        quantity, price, fee = int(calc["quantity"]), float(calc["price"]), float(calc["fee"])
        if order.side == "BUY":
            lot = self.account.lot_size
            while quantity >= lot and price * quantity + fee > self.cash:
                quantity -= lot
                fee = max(float(BOND_COST.min_commission) * self.cost_scale,
                          price * quantity * float(BOND_COST.commission) * self.cost_scale)
            if quantity < lot:
                self._no_fill(order, data, bar, "可用资金不足")
                return None
        return self._apply_fill(order, data, bar, quantity, price, fee, float(calc["reference_price"]))

    def _no_fill(self, order: Order, data: CodeData, bar: dict[str, Any], reason: str) -> None:
        if order.last_no_fill == reason:
            return
        order.last_no_fill = reason
        self._emit("no_fill", data.code, pd.Timestamp(bar["bar_end"]), side=order.side, stage=order.stage,
                   reason=f"委托未成交：{reason}", detail={"order_id": order.order_id, "bar_end": _iso(bar["bar_end"])})

    def _apply_fill(self, order: Order, data: CodeData, bar: dict[str, Any], quantity: int, price: float,
                    fee: float, reference_price: float) -> dict[str, Any]:
        code, bar_end = data.code, pd.Timestamp(bar["bar_end"])
        pos = self.positions.get(code)
        if order.side == "BUY":
            if pos is None:
                pos = self.positions[code] = Position(code=code, trade_id=order.trade_id)
            if pos.first_fill_at is None:
                pos.first_fill_at, pos.signal_at = _iso(bar_end), _iso(order.signal_at)
                pos.opened_day = _iso(bar_end)[:10]
                self.rounds_today[code] += 1
            pos.quantity += quantity
            pos.amount += price * quantity
            pos.total_entered += quantity
            pos.total_entry_cost += price * quantity
            pos.entry_fee += fee
            pos.total_entry_fee += fee
            pos.peak_close = max(pos.peak_close, price)
            pos.entry_reasons.append({"stage": order.stage, "at": _iso(bar_end), "signal_at": _iso(order.signal_at),
                                      "price": price, "quantity": quantity, "reason": order.reason})
            pos.stage_index = max(pos.stage_index, int(order.detail.get("stage_index", 0)) + 1)
            self.cash -= price * quantity + fee
            self._persist("position", self._position_record(pos))
        else:
            if pos is None or pos.quantity <= 0:
                order.status = "cancelled"
                self.pending.pop(code, None)
                return None
            quantity = min(quantity, pos.quantity // self.account.lot_size * self.account.lot_size)
            if quantity < self.account.lot_size:
                return None
            avg = pos.avg_price
            fee_share = pos.entry_fee * quantity / pos.quantity
            pos.realized += (price - avg) * quantity - fee_share - fee
            pos.entry_fee -= fee_share
            pos.amount -= avg * quantity
            pos.quantity -= quantity
            pos.exit_fee += fee
            pos.exit_amount += price * quantity
            pos.exit_quantity += quantity
            if (order.detail.get("macd_exit_stage") == "first_partial"
                    and order.filled + quantity >= order.quantity):
                # Only advance after the complete target tranche has filled. If it
                # expires partially filled, the bearish signal remains armed.
                pos.macd_first_exit_done = True
                pos.macd_peak_after_first_exit = max(pos.macd_peak_after_first_exit, price)
            self.cash += price * quantity - fee
            self.daily_realized += (price - avg) * quantity - fee_share - fee
            if pos.quantity > 0:
                self._persist("position", self._position_record(pos))
        order.filled += quantity
        order.fee += fee
        order.amount += price * quantity
        record = {"fill_id": _uid("fill", self.source, self.strategy_id, self.version, code,
                                 order.side, _iso(order.signal_at), _iso(bar_end)),
                  "trade_id": order.trade_id, "code": code,
                  "side": order.side, "stage": order.stage, "signal_at": _iso(order.signal_at),
                  "bar_at": _iso(bar["bar_start"]), "bar_end": _iso(bar_end), "price": price,
                  "reference_price": reference_price, "quantity": quantity, "fee": fee,
                  "reason": order.reason, "detail": clean_json({"order_id": order.order_id, **order.detail}),
                  "day": _iso(bar_end)[:10]}
        record = {**record, "strategy_id": self.strategy_id, "version": self.version,
                  "source": self.source}
        self.fills.append(record)
        self.fill_count += 1
        self.fee_total += fee
        if len(self.fills) > 5000:
            del self.fills[:2500]
        self._persist("fill", record)
        if order.remaining >= self.account.lot_size:
            self._persist_order(order, bar_end)
        self._persist("account", {"strategy_id": self.strategy_id, "version": self.version,
                                  "source": self.source, "cash": self.cash,
                                  "initial_cash": self.account.initial_cash})
        if pos.quantity == 0 and order.side == "SELL":
            self._close_position(pos, order, bar_end)
        if order.remaining < self.account.lot_size:
            self._finish_order(order, "filled", bar_end)
        return record

    def _finish_order(self, order: Order, status: str, at: pd.Timestamp) -> None:
        order.status = status
        if self.pending.get(order.code) is order:
            self.pending.pop(order.code, None)
        self._persist_order(order, at)

    def _close_position(self, pos: Position, order: Order, at: pd.Timestamp) -> None:
        entry_price = pos.avg_entry_price
        exit_price = pos.exit_amount / pos.exit_quantity if pos.exit_quantity else 0.0
        cost = entry_price * pos.total_entered
        record = {"trade_id": pos.trade_id, "code": pos.code, "entry_at": pos.first_fill_at,
                  "exit_at": _iso(at), "entry_price": round(entry_price, 6), "exit_price": round(exit_price, 6),
                  "quantity": pos.total_entered, "pnl": round(pos.realized, 2),
                  "ret": round(pos.realized / cost, 6) if cost else 0.0,
                  "entry_fee": round(pos.total_entry_fee, 4), "exit_fee": round(pos.exit_fee, 4),
                  "bars_held": pos.bars_held, "peak_close": pos.peak_close or None,
                  "max_gain": round(pos.peak_close / entry_price - 1, 6) if entry_price and pos.peak_close else None,
                  "exit_reason": order.reason, "exit_kind": str(order.detail.get("exit_kind") or ""),
                  "entry_reason": pos.entry_reasons[0]["reason"] if pos.entry_reasons else "",
                  "stages": pos.entry_reasons, "day": pos.opened_day}
        record = {**clean_json(record), "strategy_id": self.strategy_id, "version": self.version,
                  "source": self.source}
        self.trades.append(record)
        self._persist("trade", record)
        self.exit_slot[pos.code] = self.slot_no
        self.positions.pop(pos.code, None)
        self._persist("position", {**self._position_record(pos), "status": "closed"})

    def _position_record(self, pos: Position) -> dict[str, Any]:
        # 2026-12-12 修复：restore() 恢复账本时会读取 total_entered/realized/
        # exit_quantity 等分批成交累计字段，但本函数此前从未写入——部分卖出后
        # 落库再恢复，累计状态全部丢失（重启即错乱）。补齐写入侧，与读取侧对齐。
        return {"position_id": pos.trade_id, "strategy_id": self.strategy_id, "version": self.version,
                "code": pos.code, "trade_id": pos.trade_id, "quantity": pos.quantity, "amount": pos.amount,
                "entry_fee": pos.entry_fee, "first_fill_at": pos.first_fill_at, "signal_at": pos.signal_at,
                "stage_index": pos.stage_index, "peak_close": pos.peak_close, "bars_held": pos.bars_held,
                "rounds": pos.rounds, "entry_reasons": pos.entry_reasons, "status": "open",
                "opened_day": pos.opened_day,
                "macd_first_exit_done": pos.macd_first_exit_done,
                "macd_peak_after_first_exit": pos.macd_peak_after_first_exit,
                "total_entered": pos.total_entered, "total_entry_cost": pos.total_entry_cost,
                "total_entry_fee": pos.total_entry_fee, "realized": pos.realized,
                "exit_fee": pos.exit_fee, "exit_amount": pos.exit_amount,
                "exit_quantity": pos.exit_quantity}

    # ---------------- 决策 ----------------
    def equity_now(self) -> float:
        value = self.cash
        for pos in self.positions.values():
            value += pos.quantity * (pos.last_price or pos.avg_price)
        return value

    def on_slot(self, t: pd.Timestamp, rows: dict[str, int], data_by_code: dict[str, CodeData]) -> None:
        """在一个决策点处理全部逻辑：到期委托 → 持仓离场 → 分批入场。"""
        t = pd.Timestamp(t)
        self.start_day(t)
        self.slot_no += 1
        p, acc = self.rules, self.account
        # ---- 1. 委托到期 ----
        for code in list(self.pending):
            order = self.pending[code]
            if t > order.expires_at:
                if order.remaining >= acc.lot_size:
                    self._emit("no_fill", code, t, side=order.side, stage=order.stage,
                               reason=f"委托到期撤销：未成交{order.remaining}张（已成交{order.filled}张）",
                               detail={"order_id": order.order_id})
                self._finish_order(order, "expired", t)
        # ---- 2. 持仓：更新状态并评估离场 ----
        for code in list(self.positions):
            pos = self.positions[code]
            if pos.quantity <= 0:
                self.positions.pop(code, None)
                continue
            i = rows.get(code)
            if i is None:
                continue
            data = data_by_code[code]
            close = float(data.frame.at[i, "close"])
            pos.last_price = close
            pos.bars_held += 1
            pos.peak_close = max(pos.peak_close or 0.0, close)
            if pos.macd_first_exit_done:
                pos.macd_peak_after_first_exit = max(pos.macd_peak_after_first_exit, close)
            pending = self.pending.get(code)
            if pending is not None and pending.side == "SELL":
                continue
            reason, detail = self._exit_reason(data, i, pos, close, t)
            if not reason:
                continue
            if pending is not None:
                self._emit("no_fill", code, t, side=pending.side, stage=pending.stage,
                           reason=f"离场信号优先，撤销未完成的买入委托（未成交{pending.remaining}张）",
                           detail={"order_id": pending.order_id})
                self._finish_order(pending, "cancelled", t)
            quantity = pos.quantity
            if detail.get("exit_fraction") == "half":
                quantity = max(acc.lot_size, pos.quantity // 2 // acc.lot_size * acc.lot_size)
            elif isinstance(detail.get("exit_fraction"), (int, float)):
                fraction = min(1.0, max(0.0, float(detail["exit_fraction"])))
                quantity = min(pos.quantity, max(acc.lot_size, int(pos.quantity * fraction // acc.lot_size) * acc.lot_size))
            order = Order(order_id=_uid("order", self.source, self.strategy_id, self.version, code, "SELL", t),
                          code=code, side="SELL", stage="sell",
                          quantity=quantity, signal_at=t, expires_at=t + pd.Timedelta(minutes=acc.order_valid_minutes),
                          trade_id=pos.trade_id, reason=reason, detail=detail)
            self.pending[code] = order
            self._emit("signal", code, t, side="SELL", stage="sell", price=close, quantity=quantity,
                       reason=reason, detail=detail)
            self._persist_order(order, t)
        # ---- 3. 空仓/未满仓：分批入场 ----
        for code in self.pool:
            if code not in data_by_code:
                continue
            i = rows.get(code)
            if i is None:
                continue
            pending = self.pending.get(code)
            if pending is not None and pending.side == "SELL":
                continue
            pos = self.positions.get(code)
            data = data_by_code[code]
            sig = data.signals(p)
            close = float(data.frame.at[i, "close"])
            if pos is not None and pos.quantity > 0:
                # 已持仓：按"已成交 + 在途委托"的有效仓位判断下一批；在途委托可直接升级
                effective = pos.quantity + (pending.remaining if pending is not None else 0)
                stage = self._stage_for(effective, close)
                if stage is None:
                    continue
                self._try_buy(data, i, stage, close, t, sig, pos, pending)
            elif pending is None:
                self._try_buy(data, i, 0, close, t, sig, None, None)
        # ---- 4. 权益 ----
        self._mark(t)

    def _stage_for(self, quantity: int, close: float) -> int | None:
        """按数量判断下一批：比例距该批累计目标不足2%视为已完成。"""
        lot = self.account.lot_size
        full = int(self.equity_now() * self.account.position_pct / close // lot) * lot
        if full <= 0:
            return None
        ratio = quantity / full
        for stage, target in enumerate(self.rules.cumulative_tranches()):
            if ratio < target - _RISK_TOLERANCE:
                return stage
        return None

    def _try_buy(self, data: CodeData, i: int, stage: int, close: float, t: pd.Timestamp,
                 sig: dict[str, np.ndarray], pos: Position | None,
                 pending: Order | None) -> None:
        p, acc = self.rules, self.account
        code = data.code
        key = _STAGE_KEYS[stage]
        if not sig[key][i]:
            return
        if not sig["gate_ok"][i]:
            _met, missed = rules.requirement_notes(p, "t1", sig, i, data.frame)
            self._block(code, t, key, "gate", "规则已触发，但创业板指门禁未放行，禁止开仓/加仓",
                        {"missed": missed, "index_regime15": data.frame.at[i, "idx_regime15"]})
            return
        if pos is None:
            if not sig["time_ok"][i]:
                self._block(code, t, key, "time", "KDJ条件成立，但当前不在允许建仓时段"
                            "（9:30~9:45观察期冻结买入，或已过最晚买入时点）")
                return
            if self.slot_no - self.exit_slot[code] < p.reentry_cooldown_bars:
                self._block(code, t, key, "cooldown", f"刚卖出，{p.reentry_cooldown_bars}根5分钟内不再入场")
                return
            if self.rounds_today[code] >= p.max_rounds_per_day:
                self._block(code, t, key, "rounds", f"已达单日{p.max_rounds_per_day}回合上限")
                return
        lot = acc.lot_size
        equity = self.equity_now()
        market_value = sum(x.quantity * (x.last_price or x.avg_price) for x in self.positions.values())
        in_flight = pending.remaining if pending is not None else 0
        reserved = sum(o.quantity * float(o.detail.get("price") or close) for o in self.pending.values()
                       if o.side == "BUY" and o is not pending)
        full = int(equity * acc.position_pct / close // lot) * lot
        current = pos.quantity if pos is not None else 0
        desired = max(int(full * p.cumulative_tranches()[stage] // lot) * lot, current + in_flight + lot)
        risk = calculate_risk_limited_target_quantity(
            desired, current, close, equity, market_value, p.stop_loss_pct, self.daily_realized,
            acc.initial_cash, max_single_position_ratio=acc.max_single_position_ratio,
            max_total_exposure=acc.max_total_exposure, max_daily_loss_ratio=acc.max_daily_loss_ratio,
            max_trade_risk_ratio=acc.max_trade_risk_ratio, lot_size=lot, available_cash=self.cash,
            reserved_exposure=reserved)
        if not risk["allowed"]:
            self._block(code, t, key, "risk", f"风控拒绝：{risk['reason']}", {"risk": clean_json(risk)})
            return
        quantity = int(risk["target_quantity"]) - current - in_flight
        if quantity < lot:
            self._block(code, t, key, "risk", "风控拒绝：按当前权益与价格计算的可加数量不足1手")
            return
        met, _missed = rules.requirement_notes(p, key, sig, i, data.frame)
        stage_name = p.tranches[stage][1] if stage < len(p.tranches) else key
        target_pct = int(round(p.cumulative_tranches()[stage] * 100))
        upgraded = pending is not None
        if upgraded:
            reason = "；".join(met) + f"；{stage_name}确认成立，在途委托加量至目标仓位{target_pct}%"
        else:
            reason = "；".join(met) + f"；{stage_name}建仓至目标仓位{target_pct}%"
        detail = {"met": met, "stage_index": stage, "phase": data.frame.at[i, "phase"],
                  "node": rules.hhmm(data.frame.at[i, "node_mod"]), "values": rules.row_values(data.frame, i),
                  "price": close, "risk": clean_json(risk), "upgraded": upgraded}
        trade_id = (pos.trade_id if pos is not None
                    else _uid("trade", self.source, self.strategy_id, self.version, code, t))
        if pending is not None:
            pending.quantity += quantity
            pending.stage, pending.reason, pending.detail = key, reason, detail
            pending.expires_at = t + pd.Timedelta(minutes=acc.order_valid_minutes)
            order = pending
        else:
            order = Order(order_id=_uid("order", self.source, self.strategy_id, self.version, code,
                                      "BUY", key, t),
                          code=code, side="BUY", stage=key, quantity=quantity,
                          signal_at=t, expires_at=t + pd.Timedelta(minutes=acc.order_valid_minutes),
                          trade_id=trade_id, reason=reason, detail=detail)
            self.pending[code] = order
        self._emit("signal", code, t, side="BUY", stage=key, price=close, quantity=quantity,
                   reason=reason, detail=detail)
        self._persist_order(order, t)
        self.last_block.pop(code, None)

    def _exit_reason(self, data: CodeData, i: int, pos: Position, close: float,
                     t: pd.Timestamp) -> tuple[str, dict[str, Any]]:
        p = self.rules
        sig = data.signals(p)
        avg = pos.avg_price
        mod = int(data.frame.at[i, "mod"])
        if avg <= 0:
            return "", {}
        effective_stop_loss = min(
            float(p.stop_loss_pct),
            float(self.sell_policy.stop_loss_pct) / 100.0 if self.sell_policy is not None else float(p.stop_loss_pct),
        )
        if close <= avg * (1 - effective_stop_loss):
            reason = (f"止损：收盘{close:.3f} ≤ 止损价{avg * (1 - effective_stop_loss):.3f}"
                      f"（成本{avg:.3f}，浮亏{close / avg - 1:+.2%}）；清仓")
            return reason, {"exit_kind": "stop_loss", "avg_price": avg,
                            "effective_stop_loss_pct": effective_stop_loss * 100}
        if p.take_profit_pct > 0 and close >= avg * (1 + p.take_profit_pct):
            reason = f"止盈：浮盈{close / avg - 1:+.2%}达到{p.take_profit_pct:.1%}；清仓"
            return reason, {"exit_kind": "take_profit", "avg_price": avg}
        if mod >= _hhmm_minutes(p.force_exit):
            reason = f"尾盘强平（{p.force_exit // 100:02d}:{p.force_exit % 100:02d}后不持债过夜）；清仓"
            return reason, {"exit_kind": "force_exit", "avg_price": avg}
        if self.sell_policy is not None:
            snapshot = macd_exit_snapshot(data.frame, i, trend_minutes=30)
            decision = evaluate_macd_exit(
                self.sell_policy, snapshot,
                {"first_exit_done": pos.macd_first_exit_done,
                 "peak_after_first_exit": pos.macd_peak_after_first_exit},
                avg_entry_price=pos.avg_entry_price, close=close, peak_close=pos.macd_peak_after_first_exit,
            )
            if decision["action"] == "exit_partial":
                return decision["reason"], {
                    "exit_kind": "macd_first_partial", "exit_fraction": decision["fraction"],
                    "macd_exit_stage": "first_partial", "indicators": decision.get("indicators", {}),
                    "avg_price": pos.avg_entry_price,
                }
            if decision["action"] == "exit_all":
                return decision["reason"], {
                    "exit_kind": "macd_" + str(decision.get("stage") or "exit"),
                    "macd_exit_stage": decision.get("stage"),
                    "indicators": decision.get("indicators", {}),
                    "avg_price": pos.avg_entry_price,
                }
        if sig["sell_rule"][i]:
            met, _missed = rules.requirement_notes(p, "sell", sig, i, data.frame)
            reason = "；".join(met) + f"；三条件同时成立，清仓（成本{avg:.3f}，浮盈{close / avg - 1:+.2%}）"
            return reason, {"exit_kind": "rule_sell", "met": met, "avg_price": avg,
                            "values": rules.row_values(data.frame, i)}
        if p.exit_on_index_green != "off" and sig["gate_green"][i]:
            action = "清仓" if p.exit_on_index_green == "all" else "减仓一半"
            reason = (f"创业板指15分钟MACD转入绿区，可转债大概率回落；{action}"
                      f"（浮盈{close / avg - 1:+.2%}）")
            return reason, {"exit_kind": "index_green", "exit_fraction": p.exit_on_index_green,
                            "avg_price": avg}
        if p.entry_style == "intraday_habit" and sig["habit_late_exit"][i]:
            return ("前一日尾盘杀跌且近日常复现，按习惯提前离场；清仓",
                    {"exit_kind": "habit_late", "avg_price": avg})
        if (p.entry_style == "intraday_habit" and sig["habit_morning_exit"][i] and close > avg):
            reason = f"前一日高点出现在10:30~11:00，按习惯在高点时段落袋（浮盈{close / avg - 1:+.2%}）；清仓"
            return reason, {"exit_kind": "habit_morning", "avg_price": avg}
        if pos.bars_held >= p.max_hold_bars:
            reason = (f"已达最长持有{p.max_hold_bars}根5分钟（浮盈{close / avg - 1:+.2%}）；清仓")
            return reason, {"exit_kind": "max_hold", "avg_price": avg}
        return "", {}

    def _mark(self, t: pd.Timestamp) -> None:
        equity = self.equity_now()
        self.equity.append({"dt": _iso(t), "equity": round(equity, 2)})
        day = _iso(t)[:10]
        row = self.daily.setdefault(day, {"realized": 0.0})
        row["realized"] = round(self.daily_realized, 2)
        row["equity"] = round(equity, 2)

    # ---------------- 汇总 ----------------
    def result(self, window: dict[str, Any] | None = None) -> dict[str, Any]:
        equity = pd.Series([row["equity"] for row in self.equity], dtype=float)
        trades = pd.DataFrame(self.trades)
        metrics = compute_metrics(equity, trades, self.account.initial_cash, BARS_PER_YEAR) \
            if len(equity) else {}
        return clean_json({
            "strategy_id": self.strategy_id, "version": self.version, "name": self.strategy_set.name,
            "source": self.source, "rules_digest": self.rules.digest(), "metrics": metrics,
            "trades": self.trades, "fills": self.fill_count, "fees": round(self.fee_total, 2),
            "events": dict(self.event_counts),
            "daily": [{"day": day, **values} for day, values in self.daily.items()],
            "equity": self.equity, "window": window or {}, "open_positions": len([
                p for p in self.positions.values() if p.quantity > 0]),
        })


# ---------------------------------------------------------------------------
# 历史回放
# ---------------------------------------------------------------------------
def replay(data_by_code: dict[str, CodeData], sets: list[StrategySet], *,
           versions: dict[str, int] | None = None, days: list[Any] | None = None,
           decision_timestamps: list[Any] | None = None,
           source: str = "replay", sink: Callable[[str, dict[str, Any]], None] | None = None,
           progress: Callable[[int, int, str], None] | None = None,
           selection_mod: int = 585, cost_scale: float = 1.0,
           sell_policies: dict[str, MacdSellPolicy] | None = None) -> dict[str, Any]:
    """对所有策略集按时间顺序回放：每日09:45选债定池，之后每个5分钟决策点统一处理。

    versions: strategy_id -> 版本号（用于把结果归属到具体版本）；缺省为1。
    cost_scale: 成本倍数（佣金/滑点/最低佣金同比放大），用于过拟合护栏的压力回放。
    sell_policies: strategy_id -> immutable MACD exit policy; omitted strategies keep legacy exits.
    """
    if not data_by_code:
        raise ValueError("没有可回放的转债数据")
    versions = versions or {}
    allowed_stamps = None
    if decision_timestamps is not None:
        normalized = []
        for value in decision_timestamps:
            stamp = pd.Timestamp(value)
            if stamp.tzinfo is not None:
                stamp = stamp.tz_convert("Asia/Shanghai").tz_localize(None)
            normalized.append(stamp)
        if not normalized or len(set(normalized)) != len(normalized):
            raise ValueError("decision_timestamps must be a non-empty unique Bar sequence")
        if normalized != sorted(normalized):
            raise ValueError("decision_timestamps must be strictly increasing")
        allowed_stamps = set(normalized)
    available_stamps = {
        pd.Timestamp(stamp)
        for data in data_by_code.values()
        for stamp in data.frame["dt"]
        if allowed_stamps is None or pd.Timestamp(stamp) in allowed_stamps
    }
    if allowed_stamps is not None and available_stamps != allowed_stamps:
        missing = sorted(allowed_stamps - available_stamps)
        raise ValueError(f"replay data is missing frozen decision Bars: {missing[:3]}")
    all_days = sorted({stamp.normalize() for stamp in available_stamps})
    if days:
        wanted = {pd.Timestamp(d).normalize() for d in days}
        all_days = [d for d in all_days if d in wanted]
    if not all_days:
        raise ValueError("回放窗口内没有交易日")
    sell_policies = sell_policies or {}
    sessions = {s.strategy_id: Session(
                    s, versions.get(s.strategy_id, 1), source=source, sink=sink,
                    cost_scale=cost_scale, sell_policy=sell_policies.get(s.strategy_id))
                for s in sets}
    for session in sessions.values():
        session.cash = float(session.account.initial_cash)
    # 预计算信号（每券每套参数一次）
    for data in data_by_code.values():
        for s in sets:
            data.signals(s.rules)
    slots = sorted({
        pd.Timestamp(dt) for data in data_by_code.values() for dt in data.frame["dt"]
        if pd.Timestamp(dt).normalize() in set(all_days)
        and (allowed_stamps is None or pd.Timestamp(dt) in allowed_stamps)
    })
    total = len(slots)
    for n, t in enumerate(slots):
        day = t.normalize()
        rows = {code: i for code, data in data_by_code.items() if (i := data.row_at(t)) is not None}
        mod = t.hour * 60 + t.minute
        for session in sessions.values():
            session.start_day(day)
            # 成交：处理上一决策点到本决策点之间走完的Bar
            for code in list(session.pending):
                data = data_by_code.get(code)
                if data is None:
                    continue
                previous = t - pd.Timedelta(minutes=rules.BAR_MINUTES)
                for bar_end in data.exec_ends(previous, t):
                    bar = data.bar(bar_end)
                    if bar is not None:
                        session.on_exec_bar(data, bar, now=t)
        if mod == selection_mod:
            # 当日选债：用各券09:45决策行的特征（全部来自此前数据）
            base = {code: data.frame.iloc[i] for code, data in data_by_code.items()
                    if (i := data.row_at(t)) is not None}
            for session in sessions.values():
                sel = session.strategy_set.selection
                table = pd.DataFrame([{"code": code, **row.to_dict()} for code, row in base.items()])
                picked = rules.select_pool(table, sel.weights, pool_size=sel.pool_size,
                                           min_amount=sel.min_amount, min_hist_days=sel.min_hist_days)
                session.set_pool([item["code"] for item in picked], t,
                                 {"picked": picked, "candidates": len(table)})
        for session in sessions.values():
            session.on_slot(t, rows, data_by_code)
        if progress and (n % 96 == 0 or n == total - 1):
            progress(n + 1, total, _iso(t))
    coverage = [{"code": data.code, "name": data.name, "days": int(data.frame["day"].nunique()),
                 "first": _iso(data.frame["dt"].iloc[0]), "last": _iso(data.frame["dt"].iloc[-1])}
                for data in data_by_code.values()]
    window = {"start": _iso(all_days[0]), "end": _iso(all_days[-1]), "days": len(all_days),
              "universe": len(data_by_code), "bar_minutes": rules.BAR_MINUTES}
    return {"sets": [session.result(window) for session in sessions.values()], "window": window,
            "coverage": sorted(coverage, key=lambda x: -x["days"]),
            "paper_only": PAPER_ONLY, "execution_model": {
                "signal": "completed_5m_bar_close", "fill": "next_completed_bar_open",
                "max_participation": "per_set", "cost": {"commission": BOND_COST.commission,
                                                         "slippage": BOND_COST.slippage,
                                                         "min_commission": BOND_COST.min_commission}}}
