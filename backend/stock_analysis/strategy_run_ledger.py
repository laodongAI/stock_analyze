# -*- coding: utf-8 -*-
"""Run-scoped paper ledger primitives for four-part strategy combinations.

Every row is keyed by run_id. This repository deliberately does not reuse rs_* tables,
which are keyed by strategy_id/version and therefore cannot isolate concurrent runs.
It is persistence and risk-preflight infrastructure only; it does not start an executor.
"""
from __future__ import annotations

import json
import math
import uuid
from datetime import datetime
from typing import Any

from . import store


SCHEMA = """
CREATE TABLE IF NOT EXISTS strategy_run_ledger_account (
  run_id TEXT PRIMARY KEY,
  initial_cash REAL NOT NULL,
  available_cash REAL NOT NULL,
  frozen_cash REAL NOT NULL DEFAULT 0,
  realized_pnl REAL NOT NULL DEFAULT 0,
  peak_equity REAL NOT NULL,
  max_drawdown_pct REAL NOT NULL DEFAULT 8,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS strategy_run_ledger_event (
  event_id TEXT NOT NULL,
  run_id TEXT NOT NULL,
  occurred_at TEXT NOT NULL,
  event_type TEXT NOT NULL,
  code TEXT,
  payload_json TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY(run_id,event_id)
);
CREATE INDEX IF NOT EXISTS idx_run_ledger_event_time
  ON strategy_run_ledger_event(run_id,occurred_at);
CREATE TABLE IF NOT EXISTS strategy_run_ledger_position (
  run_id TEXT NOT NULL,
  code TEXT NOT NULL,
  trade_id TEXT NOT NULL,
  quantity INTEGER NOT NULL,
  avg_price REAL NOT NULL,
  amount REAL NOT NULL,
  entry_fee REAL NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'open',
  opened_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  payload_json TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY(run_id,code)
);
CREATE INDEX IF NOT EXISTS idx_run_ledger_position_status
  ON strategy_run_ledger_position(run_id,status);
CREATE TABLE IF NOT EXISTS strategy_run_ledger_order (
  run_id TEXT NOT NULL,
  order_id TEXT NOT NULL,
  code TEXT NOT NULL,
  side TEXT NOT NULL,
  status TEXT NOT NULL,
  quantity INTEGER NOT NULL,
  filled INTEGER NOT NULL DEFAULT 0,
  signal_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  payload_json TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY(run_id,order_id)
);
CREATE INDEX IF NOT EXISTS idx_run_ledger_order_status
  ON strategy_run_ledger_order(run_id,status);
CREATE TABLE IF NOT EXISTS strategy_run_ledger_fill (
  run_id TEXT NOT NULL,
  fill_id TEXT NOT NULL,
  order_id TEXT NOT NULL,
  code TEXT NOT NULL,
  side TEXT NOT NULL,
  bar_end TEXT NOT NULL,
  price REAL NOT NULL,
  quantity INTEGER NOT NULL,
  fee REAL NOT NULL DEFAULT 0,
  occurred_at TEXT NOT NULL,
  payload_json TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY(run_id,fill_id)
);
CREATE INDEX IF NOT EXISTS idx_run_ledger_fill_time
  ON strategy_run_ledger_fill(run_id,occurred_at);
CREATE TRIGGER IF NOT EXISTS strategy_run_ledger_fill_no_update
BEFORE UPDATE ON strategy_run_ledger_fill
BEGIN SELECT RAISE(ABORT, 'V1 run ledger fills are immutable'); END;
CREATE TRIGGER IF NOT EXISTS strategy_run_ledger_fill_no_delete
BEFORE DELETE ON strategy_run_ledger_fill
BEGIN SELECT RAISE(ABORT, 'V1 run ledger fills are immutable'); END;
CREATE TABLE IF NOT EXISTS strategy_run_ledger_equity (
  run_id TEXT NOT NULL,
  snapshot_at TEXT NOT NULL,
  cash REAL NOT NULL,
  market_value REAL NOT NULL,
  equity REAL NOT NULL,
  drawdown_pct REAL NOT NULL,
  payload_json TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY(run_id,snapshot_at)
);
"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _json(value: Any) -> str:
    return json.dumps(value or {}, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False, default=str)


def ensure_schema() -> None:
    """Own the complete V1 run-ledger schema and its forward-only migrations."""
    with store.connect() as conn:
        # executescript implicitly commits any active transaction. Start the
        # transaction inside the script so base DDL, legacy ALTERs and indexes
        # share one atomic migration boundary across concurrent workers.
        conn.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
        try:
            order_columns = {
                row[1] for row in conn.execute(
                    "PRAGMA table_info(strategy_run_ledger_order)").fetchall()
            }
            if "signal_id" not in order_columns:
                conn.execute(
                    "ALTER TABLE strategy_run_ledger_order ADD COLUMN signal_id TEXT")
            conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS uq_run_order_signal
                ON strategy_run_ledger_order(run_id,signal_id)
                WHERE signal_id IS NOT NULL""")
            conn.execute("""CREATE INDEX IF NOT EXISTS idx_run_order_queue
                ON strategy_run_ledger_order(run_id,status,side,signal_at)""")
            conn.commit()
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise


def initialize_account(run_id: str, initial_cash: float, max_drawdown_pct: float = 8) -> dict[str, Any]:
    run_id = str(run_id or "").strip()
    cash, drawdown = float(initial_cash), float(max_drawdown_pct)
    if not run_id:
        raise ValueError("run_id不能为空")
    if not math.isfinite(cash) or cash <= 0:
        raise ValueError("初始资金必须为正数")
    if not math.isfinite(drawdown) or not 0 < drawdown <= 30:
        raise ValueError("最大回撤上限必须在0到30%之间")
    ensure_schema()
    now = _now()
    with store.connect() as conn:
        conn.execute(
            """INSERT OR IGNORE INTO strategy_run_ledger_account
               (run_id,initial_cash,available_cash,frozen_cash,realized_pnl,peak_equity,
                max_drawdown_pct,updated_at) VALUES(?,?,?,0,0,?,?,?)""",
            (run_id, cash, cash, cash, drawdown, now),
        )
        row = conn.execute(
            """SELECT run_id,initial_cash,available_cash,frozen_cash,realized_pnl,
                      peak_equity,max_drawdown_pct,updated_at
               FROM strategy_run_ledger_account WHERE run_id=?""", (run_id,)
        ).fetchone()
    return _account_dict(row)


def _account_dict(row) -> dict[str, Any]:
    if row is None:
        raise ValueError("运行实例的独立模拟账户不存在")
    keys = ("run_id", "initial_cash", "available_cash", "frozen_cash", "realized_pnl",
            "peak_equity", "max_drawdown_pct", "updated_at")
    return dict(zip(keys, row))


def get_account(run_id: str) -> dict[str, Any]:
    ensure_schema()
    with store.connect() as conn:
        row = conn.execute(
            """SELECT run_id,initial_cash,available_cash,frozen_cash,realized_pnl,
                      peak_equity,max_drawdown_pct,updated_at
               FROM strategy_run_ledger_account WHERE run_id=?""", (str(run_id),)
        ).fetchone()
    return _account_dict(row)


def record_event(run_id: str, event_type: str, payload: dict[str, Any] | None = None,
                 code: str | None = None, occurred_at: str | None = None,
                 event_id: str | None = None) -> str:
    if not str(run_id or "").strip() or not str(event_type or "").strip():
        raise ValueError("run_id和event_type不能为空")
    ensure_schema()
    eid = str(event_id or uuid.uuid4().hex)
    event_at = occurred_at or _now()
    event_payload = _json(payload)
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            """SELECT occurred_at,event_type,code,payload_json
               FROM strategy_run_ledger_event WHERE run_id=? AND event_id=?""",
            (str(run_id), eid),
        ).fetchone()
        if existing:
            expected = (str(event_type), code, event_payload)
            actual = (str(existing[1]), existing[2], str(existing[3]))
            timestamp_conflict = occurred_at is not None and str(existing[0]) != event_at
            if actual != expected or timestamp_conflict:
                raise ValueError("事件幂等冲突：相同event_id对应不同事件内容")
            return eid
        conn.execute(
            """INSERT INTO strategy_run_ledger_event
               (event_id,run_id,occurred_at,event_type,code,payload_json)
               VALUES(?,?,?,?,?,?)""",
            (eid, str(run_id), event_at, str(event_type), code, event_payload),
        )
    return eid


def list_events(run_id: str, limit: int = 200) -> list[dict[str, Any]]:
    ensure_schema()
    with store.connect() as conn:
        rows = conn.execute(
            """SELECT event_id,run_id,occurred_at,event_type,code,payload_json
               FROM strategy_run_ledger_event WHERE run_id=?
               ORDER BY occurred_at DESC,rowid DESC LIMIT ?""",
            (str(run_id), max(1, min(int(limit), 2000))),
        ).fetchall()
    return [{"event_id": r[0], "run_id": r[1], "occurred_at": r[2],
             "event_type": r[3], "code": r[4], "payload": json.loads(r[5] or "{}")}
            for r in rows]


def evaluate_order_risk(*, equity: float, available_cash: float, current_exposure: float,
                        proposed_notional: float, stop_loss_pct: float,
                        max_single_position_pct: float, max_total_exposure_pct: float,
                        max_trade_loss_pct: float = 2, current_drawdown_pct: float = 0,
                        max_drawdown_pct: float = 8, quote_age_seconds: float = 0,
                        max_quote_age_seconds: float = 90,
                        current_single_exposure: float = 0) -> dict[str, Any]:
    """Fail-closed BUY preflight; all percentages are percentage points (e.g. 2 == 2%)."""
    values = (equity, available_cash, current_exposure, proposed_notional, stop_loss_pct,
              max_single_position_pct, max_total_exposure_pct, max_trade_loss_pct,
              current_drawdown_pct, max_drawdown_pct, quote_age_seconds, max_quote_age_seconds,
              current_single_exposure)
    if any(not math.isfinite(float(v)) for v in values):
        raise ValueError("风险门禁参数包含非有限数值")
    reasons: list[str] = []
    equity, available_cash = float(equity), float(available_cash)
    proposed_notional, stop_loss_pct = float(proposed_notional), float(stop_loss_pct)
    if equity <= 0 or proposed_notional <= 0 or stop_loss_pct <= 0:
        reasons.append("账户权益、拟买金额和止损比例必须为正数")
    if quote_age_seconds < 0 or quote_age_seconds > max_quote_age_seconds:
        reasons.append("行情数据过期，禁止新开仓")
    if current_drawdown_pct >= max_drawdown_pct:
        reasons.append("组合已触及最大回撤上限，禁止新开仓")
    if proposed_notional > available_cash:
        reasons.append("可用资金不足")
    if equity > 0 and (float(current_single_exposure) + proposed_notional) / equity * 100 > max_single_position_pct:
        reasons.append("单债仓位超过组合上限")
    if equity > 0 and (current_exposure + proposed_notional) / equity * 100 > max_total_exposure_pct:
        reasons.append("组合总仓位超过上限")
    risk_pct = proposed_notional / equity * stop_loss_pct if equity > 0 else math.inf
    if risk_pct > max_trade_loss_pct:
        reasons.append("该笔交易的止损风险预算超过上限")
    return {"allowed": not reasons, "reasons": reasons,
            "estimated_trade_loss_pct": round(risk_pct, 6) if math.isfinite(risk_pct) else None,
            "paper_only": True}


def record_equity(run_id: str, cash: float, market_value: float,
                  snapshot_at: str | None = None, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    cash, market_value = float(cash), float(market_value)
    if not math.isfinite(cash) or not math.isfinite(market_value) or market_value < 0:
        raise ValueError("权益快照金额不合法")
    ensure_schema()
    at = snapshot_at or _now()
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        account = conn.execute(
            "SELECT peak_equity,max_drawdown_pct FROM strategy_run_ledger_account WHERE run_id=?",
            (str(run_id),),
        ).fetchone()
        if not account:
            raise ValueError("运行实例的独立模拟账户不存在")
        equity = cash + market_value
        peak = max(float(account[0]), equity)
        drawdown = max(0.0, (peak - equity) / peak * 100) if peak > 0 else 0.0
        conn.execute(
            """INSERT OR REPLACE INTO strategy_run_ledger_equity
               (run_id,snapshot_at,cash,market_value,equity,drawdown_pct,payload_json)
               VALUES(?,?,?,?,?,?,?)""",
            (str(run_id), at, cash, market_value, equity, drawdown, _json(payload)),
        )
        conn.execute(
            """UPDATE strategy_run_ledger_account SET available_cash=?,peak_equity=?,updated_at=?
               WHERE run_id=?""", (cash, peak, _now(), str(run_id)),
        )
        max_dd = float(account[1])
        conn.commit()
    return {"run_id": str(run_id), "snapshot_at": at, "cash": cash,
            "market_value": market_value, "equity": equity, "peak_equity": peak,
            "drawdown_pct": drawdown, "drawdown_breached": drawdown >= max_dd,
            "paper_only": True}



def get_position(run_id: str, code: str) -> dict[str, Any] | None:
    ensure_schema()
    with store.connect() as conn:
        row = conn.execute(
            """SELECT trade_id,quantity,avg_price,amount,entry_fee,status,opened_at,
                      updated_at,payload_json
               FROM strategy_run_ledger_position WHERE run_id=? AND code=?""",
            (str(run_id), str(code)),
        ).fetchone()
    if row is None:
        return None
    return {"run_id": str(run_id), "code": str(code), "trade_id": row[0],
            "quantity": int(row[1]), "avg_price": float(row[2]), "amount": float(row[3]),
            "entry_fee": float(row[4]), "status": row[5], "opened_at": row[6],
            "updated_at": row[7], "payload": json.loads(row[8] or "{}")}


def list_positions(run_id: str, status: str = "open") -> list[dict[str, Any]]:
    ensure_schema()
    query = """SELECT code,trade_id,quantity,avg_price,amount,entry_fee,status,
                      opened_at,updated_at,payload_json
               FROM strategy_run_ledger_position WHERE run_id=?"""
    args: list[Any] = [str(run_id)]
    if status:
        query += " AND status=?"
        args.append(str(status))
    query += " ORDER BY code"
    with store.connect() as conn:
        rows = conn.execute(query, args).fetchall()
    return [{"run_id": str(run_id), "code": r[0], "trade_id": r[1],
             "quantity": int(r[2]), "avg_price": float(r[3]), "amount": float(r[4]),
             "entry_fee": float(r[5]), "status": r[6], "opened_at": r[7],
             "updated_at": r[8], "payload": json.loads(r[9] or "{}")} for r in rows]


def list_orders(run_id: str, status: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
    ensure_schema()
    query = """SELECT order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json
               FROM strategy_run_ledger_order WHERE run_id=?"""
    args: list[Any] = [str(run_id)]
    if status:
        query += " AND status=?"
        args.append(str(status))
    query += " ORDER BY updated_at DESC,rowid DESC LIMIT ?"
    args.append(max(1, min(int(limit), 2000)))
    with store.connect() as conn:
        rows = conn.execute(query, args).fetchall()
    return [{"run_id": str(run_id), "order_id": r[0], "code": r[1], "side": r[2],
             "status": r[3], "quantity": int(r[4]), "filled": int(r[5]),
             "signal_at": r[6], "updated_at": r[7], "payload": json.loads(r[8] or "{}")}
            for r in rows]


def list_fills(run_id: str, limit: int = 500) -> list[dict[str, Any]]:
    """List fills strictly within one run_id."""
    ensure_schema()
    with store.connect() as conn:
        rows = conn.execute(
            """SELECT fill_id,order_id,code,side,bar_end,price,quantity,fee,
                      occurred_at,payload_json
               FROM strategy_run_ledger_fill WHERE run_id=?
               ORDER BY occurred_at DESC,rowid DESC LIMIT ?""",
            (str(run_id), max(1, min(int(limit), 2000))),
        ).fetchall()
    return [{
        "run_id": str(run_id), "fill_id": r[0], "order_id": r[1],
        "code": r[2], "side": r[3], "bar_end": r[4],
        "price": float(r[5]), "quantity": int(r[6]), "fee": float(r[7]),
        "occurred_at": r[8], "payload": json.loads(r[9] or "{}"),
    } for r in rows]


def queue_sell_order(run_id: str, order: dict[str, Any]) -> dict[str, Any]:
    """Idempotently queue a SELL against this run's open position only."""
    run_id = str(run_id or "").strip()
    order_id = str(order.get("order_id") or "").strip()
    code = str(order.get("code") or "").strip()
    quantity = int(order.get("quantity") or 0)
    if not run_id or not order_id or not code or quantity <= 0:
        raise ValueError("run_id、order_id、code和正数quantity不能为空")
    if str(order.get("side") or "SELL").upper() != "SELL":
        raise ValueError("该入口只允许创建SELL委托")
    ensure_schema()
    now = str(order.get("signal_at") or _now())
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        account = conn.execute(
            "SELECT 1 FROM strategy_run_ledger_account WHERE run_id=?", (run_id,)
        ).fetchone()
        if not account:
            raise ValueError("运行实例的独立模拟账户不存在")
        position = conn.execute(
            "SELECT quantity,status FROM strategy_run_ledger_position WHERE run_id=? AND code=?",
            (run_id, code),
        ).fetchone()
        if not position or position[1] != "open" or int(position[0]) <= 0:
            raise ValueError("该运行实例没有可卖出的持仓")
        pending = conn.execute(
            """SELECT order_id,quantity,filled FROM strategy_run_ledger_order
               WHERE run_id=? AND code=? AND side='SELL'
                 AND status IN ('pending','partially_filled') LIMIT 1""",
            (run_id, code),
        ).fetchone()
        if pending:
            conn.commit()
            return {"queued": False, "reason": "已有未完成SELL委托", "order_id": pending[0]}
        if quantity > int(position[0]):
            raise ValueError("卖出委托数量超过该运行实例持仓")
        payload = dict(order)
        payload["paper_only"] = True
        conn.execute(
            """INSERT INTO strategy_run_ledger_order
               (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
               VALUES(?,?,?,'SELL','pending',?,0,?,?,?)""",
            (run_id, order_id, code, quantity, now, _now(), _json(payload)),
        )
        event_id = str(order.get("event_id") or uuid.uuid4().hex)
        conn.execute(
            """INSERT OR IGNORE INTO strategy_run_ledger_event
               (event_id,run_id,occurred_at,event_type,code,payload_json)
               VALUES(?,?,?,'SELL_ORDER_QUEUED',?,?)""",
            (event_id, run_id, now, code, _json(payload)),
        )
        conn.commit()
    return {"queued": True, "order_id": order_id, "run_id": run_id, "paper_only": True}


def record_fill(run_id: str, fill: dict[str, Any]) -> dict[str, Any]:
    """Atomically apply an idempotent fill to the run-scoped cash/position/order ledger."""
    run_id = str(run_id or "").strip()
    fill_id = str(fill.get("fill_id") or "").strip()
    order_id = str(fill.get("order_id") or "").strip()
    code = str(fill.get("code") or "").strip()
    side = str(fill.get("side") or "").upper()
    quantity = int(fill.get("quantity") or 0)
    price, fee = float(fill.get("price") or 0), float(fill.get("fee") or 0)
    if not all((run_id, fill_id, order_id, code)) or side not in ("BUY", "SELL"):
        raise ValueError("成交记录缺少run_id/fill_id/order_id/code或side非法")
    if quantity <= 0 or not math.isfinite(price) or price <= 0 or not math.isfinite(fee) or fee < 0:
        raise ValueError("成交数量、价格或费用不合法")
    ensure_schema()
    now = str(fill.get("bar_end") or _now())
    payload = dict(fill)
    payload["paper_only"] = True
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        # 根因修复（实现 bug）：原逻辑先校验委托状态、再靠 INSERT OR IGNORE 识别重复成交。
        # 当委托已全部成交（status='filled'）后重放同一 fill_id，会先命中
        # “成交与委托代码、方向或状态不匹配”异常，永远走不到查重分支，
        # 破坏 record_fill 文档承诺的幂等重放语义（重启/重试后重复成交必须安全跳过）。
        # 因此把 fill_id 查重前置到委托状态校验之前；下方 INSERT OR IGNORE 仍保留作并发兜底。
        replayed = conn.execute(
            """SELECT order_id,code,side,quantity,price,fee,bar_end
               FROM strategy_run_ledger_fill WHERE run_id=? AND fill_id=?""",
            (run_id, fill_id),
        ).fetchone()
        if replayed:
            expected = (order_id, code, side, quantity, price, fee, now)
            actual = (str(replayed[0]), str(replayed[1]), str(replayed[2]),
                      int(replayed[3]), float(replayed[4]), float(replayed[5]),
                      str(replayed[6]))
            same = (
                actual[:4] == expected[:4]
                and math.isclose(actual[4], expected[4], rel_tol=0, abs_tol=1e-8)
                and math.isclose(actual[5], expected[5], rel_tol=0, abs_tol=1e-8)
                and actual[6] == expected[6]
            )
            if not same:
                raise ValueError("成交幂等冲突：相同fill_id对应不同委托或成交内容")
            conn.commit()
            return {"applied": False, "duplicate": True, "run_id": run_id, "fill_id": fill_id}
        order_row = conn.execute(
            """SELECT code,side,status,quantity,filled,payload_json
               FROM strategy_run_ledger_order WHERE run_id=? AND order_id=?""",
            (run_id, order_id),
        ).fetchone()
        if not order_row:
            raise ValueError("待成交委托不存在")
        order_payload = json.loads(order_row[5] or "{}")
        if order_row[0] != code or order_row[1] != side or order_row[2] not in ("pending", "partially_filled"):
            raise ValueError("成交与委托代码、方向或状态不匹配")
        if quantity > int(order_row[3]) - int(order_row[4]):
            raise ValueError("成交数量超过委托剩余数量")
        inserted = conn.execute(
            """INSERT OR IGNORE INTO strategy_run_ledger_fill
               (run_id,fill_id,order_id,code,side,bar_end,price,quantity,fee,occurred_at,payload_json)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (run_id, fill_id, order_id, code, side, now, price, quantity, fee, now, _json(payload)),
        ).rowcount
        if not inserted:
            conn.commit()
            return {"applied": False, "duplicate": True, "run_id": run_id, "fill_id": fill_id}

        pos = conn.execute(
            """SELECT trade_id,quantity,avg_price,amount,entry_fee,status,opened_at,payload_json
               FROM strategy_run_ledger_position WHERE run_id=? AND code=?""",
            (run_id, code),
        ).fetchone()
        account = conn.execute(
            "SELECT available_cash,frozen_cash,realized_pnl FROM strategy_run_ledger_account WHERE run_id=?",
            (run_id,),
        ).fetchone()
        if not account:
            raise ValueError("运行实例的独立模拟账户不存在")
        cash, frozen_cash, realized_delta = float(account[0]), float(account[1]), 0.0
        risk_context = fill.get("_risk_context") if side == "BUY" else None
        if side == "BUY" and not risk_context:
            raise ValueError("买入成交缺少成交前风险复评上下文，拒绝直接记账")
        if risk_context:
            policy = dict(risk_context.get("policy") or {})
            position_prices = dict(risk_context.get("position_prices") or {})
            positions = conn.execute(
                """SELECT code,quantity,status FROM strategy_run_ledger_position
                   WHERE run_id=? AND status='open'""", (run_id,)
            ).fetchall()
            market_value = 0.0
            same_bond_value = 0.0
            for p_code, p_qty, _status in positions:
                mark = position_prices.get(p_code)
                if mark is None or not math.isfinite(float(mark)) or float(mark) <= 0:
                    raise ValueError(f"{p_code}持仓缺少有效成交前估值，风险复评失败关闭")
                value = int(p_qty) * float(mark)
                market_value += value
                if p_code == code:
                    same_bond_value += value
            pending = conn.execute(
                """SELECT order_id,quantity,filled,payload_json FROM strategy_run_ledger_order
                   WHERE run_id=? AND side='BUY' AND status IN ('pending','partially_filled')""",
                (run_id,)
            ).fetchall()
            pending_value = 0.0
            for pending_id, pending_qty, pending_filled, raw_pending in pending:
                try:
                    pending_payload = json.loads(raw_pending or "{}")
                    target = float(pending_payload.get("target_notional") or 0)
                    remaining_qty = max(0, int(pending_qty) - int(pending_filled))
                    if pending_id == order_id:
                        remaining_qty = max(0, remaining_qty - quantity)
                    if remaining_qty and (target <= 0 or int(pending_qty) <= 0):
                        raise ValueError("invalid pending order")
                    pending_value += target * remaining_qty / int(pending_qty) if pending_qty else 0
                except (TypeError, ValueError, json.JSONDecodeError, ZeroDivisionError):
                    raise ValueError("存在无法核算的未完成买入委托，成交风险复评失败关闭")
            peak = float(conn.execute(
                "SELECT peak_equity FROM strategy_run_ledger_account WHERE run_id=?", (run_id,)
            ).fetchone()[0])
            equity = cash + frozen_cash + market_value
            peak = max(peak, equity)
            conn.execute(
                "UPDATE strategy_run_ledger_account SET peak_equity=? WHERE run_id=?",
                (peak, run_id))
            allocated_reserve = (float(order_payload.get("reserved_cash") or 0)
                                 * quantity / int(order_row[3]))
            risk = evaluate_order_risk(
                equity=equity, available_cash=cash + min(frozen_cash, allocated_reserve),
                current_exposure=market_value + pending_value,
                proposed_notional=price * quantity,
                stop_loss_pct=float(risk_context["stop_loss_pct"]),
                max_single_position_pct=float(policy["max_single_position_pct"]),
                max_total_exposure_pct=float(policy["max_total_exposure_pct"]),
                max_trade_loss_pct=float(policy["max_trade_loss_pct"]),
                current_drawdown_pct=max(0.0, (peak - equity) / peak * 100) if peak > 0 else 100.0,
                max_drawdown_pct=float(policy["max_drawdown_pct"]),
                quote_age_seconds=float(risk_context["quote_age_seconds"]),
                max_quote_age_seconds=float(policy["max_quote_age_seconds"]),
                current_single_exposure=same_bond_value,
            )
            if not risk["allowed"]:
                raise ValueError("成交前风险复评拒绝买入：" + "；".join(risk["reasons"]))
            if price * quantity + fee > cash + allocated_reserve + 1e-6:
                raise ValueError("成交前可用资金与该委托冻结资金不足")
        if side == "BUY":
            if pos and pos[5] == "open":
                old_qty, old_amount, old_fee = int(pos[1]), float(pos[3]), float(pos[4])
                new_qty = old_qty + quantity
                new_amount = old_amount + price * quantity
                new_fee = old_fee + fee
                trade_id, opened_at = pos[0], pos[6]
                position_payload = json.loads(pos[7] or "{}")
            else:
                new_qty, new_amount, new_fee = quantity, price * quantity, fee
                trade_id, opened_at, position_payload = str(fill.get("trade_id") or uuid.uuid4().hex), now, {}
            actual_cost = price * quantity + fee
            reserved_total = float(order_payload.get("reserved_cash") or 0)
            if reserved_total > 0:
                allocated_reserve = reserved_total * quantity / int(order_row[3])
                if allocated_reserve > frozen_cash + 1e-6:
                    raise ValueError("冻结资金不足，拒绝记账买入成交")
                if actual_cost > cash + allocated_reserve + 1e-6:
                    raise ValueError("可用资金与冻结资金合计不足，拒绝记账买入成交")
                cash += allocated_reserve - actual_cost
                frozen_cash = max(0.0, frozen_cash - allocated_reserve)
                order_payload["reserved_cash_remaining"] = max(
                    0.0, reserved_total * (int(order_row[3]) - (int(order_row[4]) + quantity))
                    / int(order_row[3]))
            else:
                if actual_cost > cash:
                    raise ValueError("可用资金不足，拒绝记账买入成交")
                cash -= actual_cost
            avg_price = new_amount / new_qty
            status = "open"
        else:
            if not pos or pos[5] != "open" or int(pos[1]) < quantity:
                raise ValueError("卖出成交超过该运行实例可用持仓")
            old_qty, old_amount, old_fee = int(pos[1]), float(pos[3]), float(pos[4])
            avg_price = float(pos[2])
            fee_share = old_fee * quantity / old_qty
            realized_delta = (price - avg_price) * quantity - fee_share - fee
            new_qty = old_qty - quantity
            new_amount = max(0.0, old_amount - avg_price * quantity)
            new_fee = max(0.0, old_fee - fee_share)
            trade_id, opened_at = pos[0], pos[6]
            position_payload = json.loads(pos[7] or "{}")
            if (order_payload.get("macd_exit_stage") == "first_partial"
                    and int(order_row[4]) + quantity >= int(order_row[3]) and new_qty > 0):
                exit_state = dict(position_payload.get("macd_exit_state") or {})
                exit_state["first_exit_done"] = True
                exit_state["peak_after_first_exit"] = price
                position_payload["macd_exit_state"] = exit_state
            cash += price * quantity - fee
            status = "open" if new_qty > 0 else "closed"
        conn.execute(
            """INSERT INTO strategy_run_ledger_position
               (run_id,code,trade_id,quantity,avg_price,amount,entry_fee,status,opened_at,updated_at,payload_json)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(run_id,code) DO UPDATE SET trade_id=excluded.trade_id,
                 quantity=excluded.quantity,avg_price=excluded.avg_price,amount=excluded.amount,
                 entry_fee=excluded.entry_fee,status=excluded.status,updated_at=excluded.updated_at,
                 payload_json=excluded.payload_json""",
            (run_id, code, trade_id, new_qty, avg_price, new_amount, new_fee, status,
             opened_at, _now(), _json(position_payload)),
        )
        new_filled = int(order_row[4]) + quantity
        order_status = "filled" if new_filled >= int(order_row[3]) else "partially_filled"
        order_payload["last_fill_id"] = fill_id
        order_payload["last_fill_at"] = now
        # Commit the consumed Bar cursor atomically with the fill so a restart
        # cannot reuse the same Bar's volume for another partial fill.
        order_payload["last_processed_bar"] = now
        conn.execute(
            """UPDATE strategy_run_ledger_order SET filled=?,status=?,updated_at=?,payload_json=?
               WHERE run_id=? AND order_id=?""",
            (new_filled, order_status, _now(), _json(order_payload), run_id, order_id),
        )
        conn.execute(
            """UPDATE strategy_run_ledger_account SET available_cash=?,frozen_cash=?,
               realized_pnl=realized_pnl+?,updated_at=? WHERE run_id=?""",
            (cash, frozen_cash, realized_delta, _now(), run_id),
        )
        conn.execute(
            """INSERT OR IGNORE INTO strategy_run_ledger_event
               (event_id,run_id,occurred_at,event_type,code,payload_json)
               VALUES(?,?,?, ?,?,?)""",
            (uuid.uuid4().hex, run_id, now, "FILL_APPLIED", code, _json(payload)),
        )
        conn.commit()
    return {"applied": True, "duplicate": False, "run_id": run_id,
            "fill_id": fill_id, "cash": cash, "realized_pnl_delta": realized_delta,
            "position_quantity": new_qty, "position_status": status,
            "order_status": order_status, "paper_only": True}



def update_position_payload(run_id: str, code: str, updates: dict[str, Any]) -> dict[str, Any]:
    """Merge strategy state into one run-scoped position without changing its accounting."""
    ensure_schema()
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT payload_json FROM strategy_run_ledger_position WHERE run_id=? AND code=? AND status='open'",
            (str(run_id), str(code)),
        ).fetchone()
        if not row:
            raise ValueError("运行实例没有可更新的持仓")
        payload = json.loads(row[0] or "{}")
        payload.update(dict(updates or {}))
        conn.execute(
            "UPDATE strategy_run_ledger_position SET payload_json=?,updated_at=? WHERE run_id=? AND code=?",
            (_json(payload), _now(), str(run_id), str(code)),
        )
        conn.commit()
    return payload
