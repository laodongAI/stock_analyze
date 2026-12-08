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
    with store.connect() as conn:
        conn.executescript(SCHEMA)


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
    with store.connect() as conn:
        conn.execute(
            """INSERT OR IGNORE INTO strategy_run_ledger_event
               (event_id,run_id,occurred_at,event_type,code,payload_json)
               VALUES(?,?,?,?,?,?)""",
            (eid, str(run_id), occurred_at or _now(), str(event_type), code, _json(payload)),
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
                        max_quote_age_seconds: float = 90) -> dict[str, Any]:
    """Fail-closed BUY preflight; all percentages are percentage points (e.g. 2 == 2%)."""
    values = (equity, available_cash, current_exposure, proposed_notional, stop_loss_pct,
              max_single_position_pct, max_total_exposure_pct, max_trade_loss_pct,
              current_drawdown_pct, max_drawdown_pct, quote_age_seconds, max_quote_age_seconds)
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
    if equity > 0 and proposed_notional / equity * 100 > max_single_position_pct:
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
