# -*- coding: utf-8 -*-
"""策略集实时模拟引擎。

交易时段每15秒一轮：
  1) 用新走完的1分钟Bar撮合在途委托（只用信号之后开始、且已经走完的Bar）；
  2) 每到一个新的5分钟边界（延迟约20秒等行情落库）：刷新监控池行情，
     调用与回放完全相同的 Session.on_slot 做决策；
  3) 结果只写 rs_* 模拟账本（source=paper）。

决策逻辑、账本、成交与风控全部复用 strategy_set_engine.Session——与回测是同一份代码，
因此"回测能看到的买卖原因"与"实时模拟给出的买卖原因"逐字一致。

红线：模拟专用，不 import trading/em_client，不向任何真实账户发送委托。
"""
from __future__ import annotations

import threading
from datetime import datetime
from typing import Any

import pandas as pd

from stock_analysis import strategy_set_rules as rules
from stock_analysis.log import get_logger
from stock_analysis.strategy_set_data import LiveMarket
from stock_analysis.strategy_set_engine import CodeData, PAPER_ONLY, Session, _iso

log = get_logger("strategy_set_live")

DECISION_DELAY_SECONDS = 20      # 5分钟边界后等行情落库再决策
POOL_CANDIDATES = 40             # 每日选债的候选数量（按成交额）
PAPER_SOURCE = "paper"
_EMPTY_FRAME = None


def _empty_frame() -> pd.DataFrame:
    global _EMPTY_FRAME
    if _EMPTY_FRAME is None:
        _EMPTY_FRAME = rules.empty_frame()
    return _EMPTY_FRAME


class RuleSetLiveEngine:
    """可停止、可重启、单实例的策略集实时模拟引擎。"""

    def __init__(self, market: Any = None, interval_seconds: int = 15,
                 decision_delay_seconds: int = DECISION_DELAY_SECONDS,
                 ledger: Any = None, calendar: Any = None):
        self.market = market or LiveMarket()
        if ledger is None or calendar is None:
            from infrastructure.legacy.strategy_set_live_ledger import LegacyStrategySetLiveLedger
            from infrastructure.legacy.strategy_set_read_repository import LegacyStrategySetCalendar
            from stock_analysis import store, strategy_set_store
            ledger = ledger or LegacyStrategySetLiveLedger(strategy_set_store)
            calendar = calendar or LegacyStrategySetCalendar(store)
        self.ledger = ledger
        self.calendar = calendar
        self.interval_seconds = max(5, int(interval_seconds))
        self.decision_delay_seconds = max(0, int(decision_delay_seconds))
        self._lock = threading.Lock()
        self._tick_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.sessions: dict[tuple[str, int], Session] = {}
        self.last_slot: dict[tuple[str, int], pd.Timestamp] = {}
        self.pool_day: dict[tuple[str, int], pd.Timestamp] = {}
        self.pool_info: dict[tuple[str, int], dict[str, Any]] = {}
        self.data: dict[tuple[str, int], dict[str, CodeData]] = {}
        self.board: dict[tuple[str, int], dict[str, Any]] = {}
        self.items: dict[str, dict[str, Any]] = {}
        self.last_tick_at: str | None = None
        self.last_error: str | None = None
        self.last_result: dict[str, Any] | None = None

    # ---------------- 线程 ----------------
    def start(self) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop_event = threading.Event()
            self._thread = threading.Thread(target=self._loop, daemon=True, name="rule-set-live-engine")
            self._thread.start()
            return True

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.last_result = self.tick()
                self.last_tick_at = datetime.now().isoformat(timespec="seconds")
                self.last_error = None
            except Exception as exc:
                self.last_error = str(exc)[:400]
                log.exception("策略集实时模拟引擎异常")
            self._stop_event.wait(self.interval_seconds)

    def stop(self, timeout: float = 10.0) -> bool:
        self._stop_event.set()
        thread = self._thread
        if thread is None:
            return True
        thread.join(max(0.0, float(timeout)))
        stopped = not thread.is_alive()
        if stopped:
            with self._lock:
                self._thread = None
        return stopped

    # ---------------- 会话 ----------------
    def _sink(self, kind: str, record: dict[str, Any]) -> None:
        """账本落库；写库失败只记日志，不能让模拟线程停摆。"""
        try:
            sid, version = record["strategy_id"], int(record["version"])
            if kind == "event":
                self.ledger.record_events([record], PAPER_SOURCE)
            elif kind == "fill":
                self.ledger.record_fill(record, PAPER_SOURCE)
            elif kind == "trade":
                self.ledger.record_trade(record, PAPER_SOURCE)
            elif kind == "order":
                self.ledger.upsert_order(record)
            elif kind == "position":
                self.ledger.upsert_position(record)
            elif kind == "account":
                self.ledger.save_account(sid, version, PAPER_SOURCE, record["cash"], record["initial_cash"])
        except Exception as exc:
            log.error("策略集模拟账本落库失败 kind=%s: %s", kind, exc)

    def _load_sessions(self, now: pd.Timestamp) -> None:
        """同步"启用模拟的版本"到内存会话；新建的会话从账本恢复持仓、在途委托与现金。"""
        wanted = {(c["strategy_id"], int(c["version"])) for c in self.ledger.paper_enabled_versions()}
        for key in list(self.sessions):
            if key not in wanted:
                self.sessions.pop(key, None)
                self.last_slot.pop(key, None)
                self.pool_day.pop(key, None)
                self.data.pop(key, None)
                self.board.pop(key, None)
        today = now.normalize()
        for key in sorted(wanted):
            if key in self.sessions:
                continue
            strategy_set = self.ledger.load_strategy_set(*key)
            if strategy_set is None:
                log.error("策略集版本不存在，跳过实时模拟 strategy=%s version=%s", *key)
                continue
            sid, version = key
            session = Session(strategy_set, version, source=PAPER_SOURCE, sink=self._sink)
            opened = self.ledger.list_positions(sid, version, status=None)
            rounds: dict[str, int] = {}
            for row in opened:
                if row.get("opened_day") == _iso(today)[:10]:
                    rounds[row["code"]] = rounds.get(row["code"], 0) + 1
            account = self.ledger.get_account(sid, version, PAPER_SOURCE)
            orders = self.ledger.list_orders(sid, version, status="pending")
            session.restore(
                cash=account["cash"] if account else None,
                positions=[r for r in opened if r["status"] == "open"],
                orders=orders, rounds=rounds,
                daily_realized=self.ledger.trade_metrics(PAPER_SOURCE, sid, version, day=_iso(today)[:10])["pnl"],
                at=now)
            for order in session.pending.values():
                # 已落库的成交不再重复入账：把"已处理到的Bar"推进到最后一笔成交
                done = [f for f in self.ledger.list_fills(PAPER_SOURCE, sid, version, code=order.code, limit=2000)
                        if (f.get("detail") or {}).get("order_id") == order.order_id]
                if done:
                    session.last_bar[order.code] = max(pd.Timestamp(f["bar_end"]) for f in done)
                    order.fee = round(sum(f["fee"] for f in done), 6)
                    order.amount = round(sum(f["price"] * f["quantity"] for f in done), 6)
            self.sessions[key] = session
            self.data[key] = {}
            # 重启/中途启用：只从当前这个5分钟边界开始决策，不补做此前时点；
            # 且游标不得早于在途委托/当日持仓的信号时刻——否则会用"已含该时点成交"的持仓重做该时点决策
            anchor = (now - pd.Timedelta(seconds=self.decision_delay_seconds)).floor("5min")
            decided = [order.signal_at for order in session.pending.values()]
            decided += [pd.Timestamp(pos.signal_at) for pos in session.positions.values()
                        if pos.signal_at and pos.opened_day == _iso(today)[:10]]
            self.last_slot[key] = max([anchor - pd.Timedelta(minutes=rules.BAR_MINUTES), *decided])
            log.info("策略集实时模拟会话就绪 strategy=%s version=%s 持仓=%d 在途=%d",
                     sid, version, len(session.positions), len(session.pending))

    def _item(self, code: str) -> dict[str, Any]:
        if code not in self.items:
            try:
                self.items[code] = self.market.profile(code) or {"code": code}
            except Exception:
                self.items[code] = {"code": code}
        return self.items[code]

    def _build(self, code: str, item: dict[str, Any], index_5m: pd.DataFrame | None) -> CodeData | None:
        from .strategy_set_data import make_code_data
        bond = self.market.bond_5m(code)
        stock = self.market.stock_5m(item["stock_code"]) if item.get("stock_code") else None
        return make_code_data(code, bond, stock, index_5m, name=str(item.get("name") or ""),
                              listing_date=item.get("listing_date"), status=item.get("status"),
                              stock_code=item.get("stock_code"))

    # ---------------- 每轮 ----------------
    def tick(self, now: datetime | None = None) -> dict[str, Any]:
        current = self.calendar.exchange_local_datetime(now)
        if not self.calendar.is_trading_time(current):
            return {"skipped": "not_trading_time", "at": _iso(current), "paper_only": PAPER_ONLY}
        with self._tick_lock:
            return self._tick(current.replace(tzinfo=None))

    def _tick(self, now: pd.Timestamp) -> dict[str, Any]:
        now = pd.Timestamp(now)
        self._load_sessions(now)
        minute_now = now.floor("min")
        result: dict[str, Any] = {"at": _iso(now), "sessions": len(self.sessions), "fills": 0,
                                  "slots": 0, "errors": [], "paper_only": PAPER_ONLY}
        # ---- 1. 用新走完的1分钟Bar撮合在途委托 ----
        for key, session in list(self.sessions.items()):
            for code, order in list(session.pending.items()):
                try:
                    bars = self.market.bond_1m(code)
                    if bars is None or len(bars) == 0:
                        continue
                    decision = self.data.get(key, {}).get(code)
                    item = self._item(code)
                    exec_data = CodeData(
                        code=code, frame=decision.frame if decision is not None else _empty_frame(),
                        listing_date=item.get("listing_date"), status=item.get("status"),
                        bar_minutes=1, exec_bars=bars)
                    for bar_end in exec_data.exec_ends(order.signal_at, minute_now):
                        bar = exec_data.bar(bar_end)
                        if bar is None:
                            continue
                        if session.on_exec_bar(exec_data, bar, now=minute_now):
                            result["fills"] += 1
                except Exception as exc:
                    result["errors"].append(f"{key[0]}@{key[1]} {code} 撮合失败：{str(exc)[:160]}")
        # ---- 2. 新的5分钟边界：决策 ----
        target = (now - pd.Timedelta(seconds=self.decision_delay_seconds)).floor("5min")
        for key, session in list(self.sessions.items()):
            try:
                for t in self._pending_slots(key, target):
                    self._run_slot(key, session, t)
                    self.last_slot[key] = t
                    result["slots"] += 1
            except Exception as exc:
                result["errors"].append(f"{key[0]}@{key[1]} 决策失败：{str(exc)[:160]}")
                log.exception("策略集决策失败 strategy=%s version=%s", *key)
        self.last_tick_at = _iso(now)
        self.last_result = result
        return result

    def _pending_slots(self, key: tuple[str, int], target: pd.Timestamp) -> list[pd.Timestamp]:
        from .data import bar_grid
        last = self.last_slot.get(key)
        if last is None:
            return []
        return [t for t in bar_grid(target.normalize(), rules.BAR_MINUTES)
                if last < t <= target]

    def _run_slot(self, key: tuple[str, int], session: Session, t: pd.Timestamp) -> None:
        day = t.normalize()
        session.start_day(day)
        sid, version = key
        minute = t.hour * 60 + t.minute
        index_5m = self.market.index_5m()
        selected_now = False
        if self.pool_day.get(key) != day and minute >= 585:
            # ---- 当日选债（09:45）：候选按成交额排序，特征只来自此前数据 ----
            built: dict[str, CodeData] = {}
            for item in self.market.candidates(limit=POOL_CANDIDATES):
                try:
                    data = self._build(str(item["code"]), item, index_5m)
                except Exception as exc:
                    log.debug("候选 %s 行情构建失败：%s", item.get("code"), exc)
                    continue
                if data is not None and data.row_at(t) is not None:
                    built[data.code] = data
                    self.items[data.code] = dict(item)
            sel = session.strategy_set.selection
            table = pd.DataFrame([{"code": code, **data.frame.iloc[i].to_dict()}
                                  for code, data in built.items()
                                  if (i := data.row_at(t)) is not None])
            picked = rules.select_pool(table, sel.weights, pool_size=sel.pool_size,
                                       min_amount=sel.min_amount, min_hist_days=sel.min_hist_days)
            session.set_pool([p["code"] for p in picked], t, {"picked": picked, "candidates": len(table)})
            self.pool_day[key] = day
            self.pool_info[key] = {"day": _iso(day)[:10], "selected_at": _iso(t), "picked": picked,
                                   "candidates": int(len(table))}
            self.data[key] = {code: built[code] for code in session.pool if code in built}
            selected_now = True
        tracked = set(session.pool) | set(session.positions) | set(session.pending)
        if selected_now:
            # 选债时刚构建过监控池行情，只需补此前遗留的持仓/在途券；其它决策点一律刷新
            tracked -= set(self.data[key])
        # ---- 刷新持仓/在途/监控池行情（已完成Bar，不含形成中的Bar）----
        for code in sorted(tracked):
            try:
                data = self._build(code, self._item(code), index_5m)
            except Exception as exc:
                log.debug("刷新 %s 行情失败：%s", code, exc)
                continue
            if data is not None:
                self.data[key][code] = data
        data_by_code = self.data[key]
        rows = {code: i for code, data in data_by_code.items() if (i := data.row_at(t)) is not None}
        session.on_slot(t, rows, data_by_code)
        self.board[key] = self._make_board(session, t, rows, data_by_code)
        if rows:
            # 门禁快照取本决策点的指数特征（不用帧的最后一行：那可能是尚未走完的形成中Bar）
            first = next(iter(rows))
            self.gate = _gate_snapshot(data_by_code[first].frame.iloc[rows[first]])

    def _make_board(self, session: Session, t: pd.Timestamp, rows: dict[str, int],
                    data_by_code: dict[str, CodeData]) -> dict[str, Any]:
        """决策看板快照：监控池内每只券在这一时点的条件清单与判定。"""
        out = []
        for code in session.pool:
            i = rows.get(code)
            if i is None:
                continue
            data = data_by_code[code]
            sig = data.signals(session.rules)
            pos = session.positions.get(code)
            pending = session.pending.get(code)
            if pending is not None:
                verdict, tag = ("买入委托待成交" if pending.side == "BUY" else "卖出委托待成交"), "warning"
            elif pos is not None and pos.quantity > 0:
                verdict, tag = f"持有 {pos.quantity} 张", "info"
            elif sig["buy1"][i]:
                verdict, tag = "试探买点成立", "buy"
            elif sig["t1"][i]:
                verdict, tag = "规则触发·未放行", "warning"
            elif sig["sell_rule"][i]:
                verdict, tag = "顶部卖出形态（无持仓）", "sell"
            else:
                verdict, tag = "观察", "info"
            row = data.frame.iloc[i]
            out.append({
                "code": code, "name": data.name, "close": float(row["close"]),
                "phase": row["phase"], "node": rules.hhmm(row["node_mod"]),
                "kdj": {"k": _f(row["k15l"]), "d": _f(row["d15l"]), "j": _f(row["j15l"]),
                        "forming": int(row["f15_bars"] or 0) > 0},
                "volume_ratio": _f(data.frame.at[i, "c15_vr"]),
                "position": None if pos is None else {
                    "quantity": pos.quantity, "avg_price": round(pos.avg_price, 4),
                    "stage_index": pos.stage_index,
                    "unrealized_pct": round(float(row["close"]) / pos.avg_price - 1, 6) if pos.avg_price else None},
                "pending": None if pending is None else {
                    "side": pending.side, "stage": pending.stage, "remaining": pending.remaining},
                "verdict": verdict, "tag": tag,
                "checklist": rules.checklist(data.frame, i, session.rules),
            })
        return {"slot": _iso(t), "rows": out}

    # ---------------- 状态 ----------------
    def status(self) -> dict[str, Any]:
        thread = self._thread
        sessions = []
        for (sid, version), session in self.sessions.items():
            pool = self.pool_info.get((sid, version)) or {}
            sessions.append({
                "strategy_id": sid, "version": version, "name": session.strategy_set.name,
                "pool": session.pool, "pool_selected_at": pool.get("selected_at"),
                "pool_candidates": pool.get("candidates"),
                "positions": sum(1 for p in session.positions.values() if p.quantity > 0),
                "pending": len(session.pending), "cash": round(session.cash, 2),
                "equity": round(session.equity_now(), 2),
                "trades": len(session.trades), "fills": session.fill_count,
                "last_slot": _iso(self.last_slot[(sid, version)]) if (sid, version) in self.last_slot else None,
            })
        return {"running": bool(thread and thread.is_alive()), "paper_only": PAPER_ONLY,
                "interval_seconds": self.interval_seconds,
                "decision_delay_seconds": self.decision_delay_seconds,
                "last_tick_at": self.last_tick_at, "last_error": self.last_error,
                "last_result": self.last_result, "market_open": self.calendar.is_trading_time(),
                "sessions": sessions}

    def board_rows(self) -> list[dict[str, Any]]:
        out = []
        for (sid, version), snapshot in self.board.items():
            out.append({"strategy_id": sid, "version": version, "slot": snapshot["slot"],
                        "rows": snapshot["rows"]})
        return out

    def market_gate(self) -> dict[str, Any]:
        """创业板指门禁的最近一次快照（来自最新决策点，不含形成中的Bar）。"""
        snapshot = getattr(self, "gate", None)
        if snapshot:
            return dict(snapshot)
        return {"as_of": None, "regime15": "unknown", "available": False,
                "index_code": rules.INDEX_CODE, "index_name": rules.INDEX_NAME}


def _f(value: Any, digits: int = 4) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, digits) if pd.notna(number) else None


def _gate_snapshot(row: pd.Series) -> dict[str, Any]:
    regime = row["idx_regime15"]
    return {
        "as_of": _iso(row["dt"]),
        "regime15": regime if isinstance(regime, str) else "unknown",
        "hist15": _f(row["idx_hist15"]), "hist15_prev": _f(row["idx_hist15_prev"]),
        "volume_ratio": _f(row["idx_vr15"]), "hist5": _f(row["idx_hist5"]),
        "day_ret": _f(row["idx_day_ret"]), "available": float(row["idx_available"] or 0) >= 1,
        "index_code": rules.INDEX_CODE, "index_name": rules.INDEX_NAME,
    }


__all__ = [
    "RuleSetLiveEngine", "DECISION_DELAY_SECONDS", "POOL_CANDIDATES",
    "PAPER_SOURCE",
]
