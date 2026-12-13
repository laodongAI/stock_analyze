"""Append-only paper account ledger with idempotent orders and fills."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sqlite3
import uuid
from typing import Any, Mapping

from backend.strategy_v2.infrastructure.strategy_repository import canonical_json


class AccountError(RuntimeError):
    pass


class IdempotencyConflict(AccountError):
    pass


class SQLitePaperAccountRepository:
    def __init__(self, database_path: str | None = None) -> None:
        self.database_path = database_path or os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db")
        if self.database_path != ":memory:":
            Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=10000")
        return db

    def initialize(self) -> None:
        with closing(self._connect()) as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS paper_accounts(
              account_id TEXT PRIMARY KEY, name TEXT NOT NULL,
              cash REAL NOT NULL CHECK(cash>=0), frozen_cash REAL NOT NULL DEFAULT 0 CHECK(frozen_cash>=0),
              created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS paper_positions(
              account_id TEXT NOT NULL REFERENCES paper_accounts(account_id),
              symbol TEXT NOT NULL, quantity INTEGER NOT NULL DEFAULT 0 CHECK(quantity>=0),
              frozen_quantity INTEGER NOT NULL DEFAULT 0 CHECK(frozen_quantity>=0),
              average_price REAL NOT NULL DEFAULT 0,
              PRIMARY KEY(account_id,symbol));
            CREATE TABLE IF NOT EXISTS paper_orders(
              order_id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES paper_accounts(account_id),
              run_id TEXT NOT NULL, snapshot_id TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL,
              quantity INTEGER NOT NULL, remaining_quantity INTEGER NOT NULL,
              status TEXT NOT NULL, idempotency_key TEXT NOT NULL UNIQUE,
              signal_timestamp TEXT NOT NULL, strategy_version TEXT NOT NULL,
              limit_price REAL NOT NULL, fee_rate REAL NOT NULL, reserved_cash REAL NOT NULL DEFAULT 0,
              created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS paper_fills(
              fill_id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES paper_orders(order_id),
              timestamp TEXT NOT NULL, quantity INTEGER NOT NULL, price REAL NOT NULL, fee REAL NOT NULL,
              idempotency_key TEXT NOT NULL UNIQUE);
            CREATE TABLE IF NOT EXISTS paper_ledger_events(
              event_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, event_type TEXT NOT NULL,
              reference_id TEXT NOT NULL, amount REAL NOT NULL DEFAULT 0, quantity INTEGER NOT NULL DEFAULT 0,
              idempotency_key TEXT NOT NULL UNIQUE, payload_json TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TRIGGER IF NOT EXISTS paper_fills_no_update BEFORE UPDATE ON paper_fills
              BEGIN SELECT RAISE(ABORT,'paper fills are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS paper_fills_no_delete BEFORE DELETE ON paper_fills
              BEGIN SELECT RAISE(ABORT,'paper fills are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS paper_ledger_no_update BEFORE UPDATE ON paper_ledger_events
              BEGIN SELECT RAISE(ABORT,'paper ledger is append-only'); END;
            CREATE TRIGGER IF NOT EXISTS paper_ledger_no_delete BEFORE DELETE ON paper_ledger_events
              BEGIN SELECT RAISE(ABORT,'paper ledger is append-only'); END;
            CREATE INDEX IF NOT EXISTS idx_paper_orders_run ON paper_orders(run_id,created_at);
            CREATE INDEX IF NOT EXISTS idx_paper_fills_order ON paper_fills(order_id,timestamp);
            """)

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _event(db: sqlite3.Connection, account_id: str, event_type: str, reference_id: str,
               amount: float, quantity: int, key: str, payload: Mapping[str, Any]) -> None:
        db.execute("INSERT INTO paper_ledger_events VALUES(?,?,?,?,?,?,?,?,?)",
                   (str(uuid.uuid4()), account_id, event_type, reference_id, amount, quantity,
                    key, canonical_json(payload), SQLitePaperAccountRepository._now()))

    def create_account(self, name: str, starting_cash: float) -> dict[str, Any]:
        if not name.strip() or not isinstance(starting_cash, (int, float)) or isinstance(starting_cash, bool) or not math.isfinite(float(starting_cash)) or starting_cash <= 0:
            raise ValueError("账户名称和正数初始资金必填")
        account_id, now = str(uuid.uuid4()), self._now()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO paper_accounts VALUES(?,?,?,0,?)",
                       (account_id, name.strip(), float(starting_cash), now))
            self._event(db, account_id, "ACCOUNT_OPENED", account_id, float(starting_cash), 0,
                        f"account-open:{account_id}", {"starting_cash": starting_cash})
            db.execute("COMMIT")
        return self.get_account(account_id)

    def submit_order(self, *, account_id: str, run_id: str, snapshot_id: str,
                     symbol: str, side: str, quantity: int, limit_price: float,
                     fee_rate: float, idempotency_key: str, signal_timestamp: datetime,
                     strategy_version: str) -> dict[str, Any]:
        if side not in {"BUY", "SELL"} or quantity <= 0 or limit_price <= 0 or fee_rate < 0:
            raise ValueError("订单参数无效")
        if not idempotency_key or not run_id or not snapshot_id or not strategy_version:
            raise ValueError("订单必须绑定幂等键、run、snapshot 和策略版本")
        if signal_timestamp.tzinfo is None:
            raise ValueError("signal_timestamp 必须包含时区")
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT * FROM paper_orders WHERE idempotency_key=?",
                                   (idempotency_key,)).fetchone()
            if existing:
                same = (existing["account_id"] == account_id and existing["run_id"] == run_id
                        and existing["snapshot_id"] == snapshot_id and existing["symbol"] == symbol
                        and existing["side"] == side and existing["quantity"] == quantity
                        and existing["limit_price"] == limit_price)
                if not same:
                    raise IdempotencyConflict("订单幂等键已被不同订单参数占用")
                db.execute("COMMIT")
                return dict(existing)
            account = db.execute("SELECT * FROM paper_accounts WHERE account_id=?", (account_id,)).fetchone()
            if account is None:
                raise AccountError("模拟账户不存在")
            reserve = 0.0
            if side == "BUY":
                reserve = quantity * limit_price * (1.0 + fee_rate)
                if account["cash"] - account["frozen_cash"] < reserve:
                    raise AccountError("可用资金不足，拒绝冻结订单资金")
                db.execute("UPDATE paper_accounts SET frozen_cash=frozen_cash+? WHERE account_id=?",
                           (reserve, account_id))
            else:
                position = db.execute("SELECT * FROM paper_positions WHERE account_id=? AND symbol=?",
                                      (account_id, symbol)).fetchone()
                available = 0 if position is None else position["quantity"] - position["frozen_quantity"]
                if available < quantity:
                    raise AccountError("可卖持仓不足")
                db.execute("UPDATE paper_positions SET frozen_quantity=frozen_quantity+? WHERE account_id=? AND symbol=?",
                           (quantity, account_id, symbol))
            order_id, now = str(uuid.uuid4()), self._now()
            db.execute("""INSERT INTO paper_orders
                (order_id,account_id,run_id,snapshot_id,symbol,side,quantity,remaining_quantity,
                 status,idempotency_key,signal_timestamp,strategy_version,limit_price,fee_rate,reserved_cash,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (order_id, account_id, run_id, snapshot_id, symbol, side, quantity, quantity,
                 "open", idempotency_key, signal_timestamp.isoformat(), strategy_version,
                 limit_price, fee_rate, reserve, now))
            self._event(db, account_id, "ORDER_SUBMITTED", order_id, 0,
                        quantity if side == "SELL" else 0, f"order:{idempotency_key}",
                        {"symbol": symbol, "side": side, "quantity": quantity, "snapshot_id": snapshot_id,
                         "reserved_cash": reserve})
            db.execute("COMMIT")
        return self.get_order(order_id)

    def record_fill(self, *, order_id: str, timestamp: datetime, quantity: int,
                    price: float, fee: float, idempotency_key: str) -> dict[str, Any]:
        if timestamp.tzinfo is None or quantity <= 0 or price <= 0 or fee < 0 or not idempotency_key:
            raise ValueError("成交参数无效")
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT * FROM paper_fills WHERE idempotency_key=?",
                                  (idempotency_key,)).fetchone()
            if existing:
                same = (existing["order_id"] == order_id and existing["timestamp"] == timestamp.isoformat()
                        and existing["quantity"] == quantity and existing["price"] == price and existing["fee"] == fee)
                if not same:
                    raise IdempotencyConflict("成交幂等键已被不同成交参数占用")
                db.execute("COMMIT")
                return dict(existing)
            order = db.execute("SELECT * FROM paper_orders WHERE order_id=?", (order_id,)).fetchone()
            if order is None or order["status"] not in {"open", "partial"}:
                raise AccountError("订单不存在或已结束")
            if quantity > order["remaining_quantity"]:
                raise AccountError("成交数量超过订单剩余数量")
            account_id, symbol, side = order["account_id"], order["symbol"], order["side"]
            gross = quantity * price
            if side == "BUY":
                allocated_reserve = order["reserved_cash"] * quantity / order["remaining_quantity"]
                actual_cost = gross + fee
                if actual_cost > allocated_reserve + 1e-8:
                    raise AccountError("成交成本超过冻结资金，拒绝记账")
                db.execute("UPDATE paper_accounts SET cash=cash-?,frozen_cash=frozen_cash-? WHERE account_id=?",
                           (actual_cost, allocated_reserve, account_id))
                position = db.execute("SELECT * FROM paper_positions WHERE account_id=? AND symbol=?",
                                      (account_id, symbol)).fetchone()
                old_qty = 0 if position is None else position["quantity"]
                old_avg = 0.0 if position is None else position["average_price"]
                new_qty = old_qty + quantity
                new_avg = ((old_qty * old_avg) + gross + fee) / new_qty
                db.execute("""INSERT INTO paper_positions(account_id,symbol,quantity,frozen_quantity,average_price)
                    VALUES(?,?,?,0,?) ON CONFLICT(account_id,symbol) DO UPDATE SET
                    quantity=excluded.quantity,average_price=excluded.average_price""",
                    (account_id, symbol, new_qty, new_avg))
                new_reserved = order["reserved_cash"] - allocated_reserve
                db.execute("UPDATE paper_orders SET reserved_cash=? WHERE order_id=?", (new_reserved, order_id))
            else:
                position = db.execute("SELECT * FROM paper_positions WHERE account_id=? AND symbol=?",
                                      (account_id, symbol)).fetchone()
                if position is None or position["frozen_quantity"] < quantity or position["quantity"] < quantity:
                    raise AccountError("卖出冻结持仓不足")
                db.execute("""UPDATE paper_positions SET quantity=quantity-?,frozen_quantity=frozen_quantity-?
                    WHERE account_id=? AND symbol=?""", (quantity, quantity, account_id, symbol))
                db.execute("UPDATE paper_accounts SET cash=cash+? WHERE account_id=?",
                           (gross - fee, account_id))
            remaining = order["remaining_quantity"] - quantity
            status = "filled" if remaining == 0 else "partial"
            db.execute("UPDATE paper_orders SET remaining_quantity=?,status=? WHERE order_id=?",
                       (remaining, status, order_id))
            fill_id = str(uuid.uuid4())
            db.execute("INSERT INTO paper_fills VALUES(?,?,?,?,?,?,?)",
                       (fill_id, order_id, timestamp.isoformat(), quantity, price, fee, idempotency_key))
            self._event(db, account_id, "FILL_RECORDED", fill_id,
                        -gross - fee if side == "BUY" else gross - fee,
                        quantity if side == "BUY" else -quantity, f"fill-event:{idempotency_key}",
                        {"order_id": order_id, "symbol": symbol, "side": side, "price": price, "fee": fee})
            db.execute("COMMIT")
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM paper_fills WHERE fill_id=?", (fill_id,)).fetchone()
        return dict(row)

    def cancel_order(self, order_id: str, *, idempotency_key: str) -> dict[str, Any]:
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            order = db.execute("SELECT * FROM paper_orders WHERE order_id=?", (order_id,)).fetchone()
            if order is None:
                raise AccountError("订单不存在")
            if order["status"] in {"cancelled", "filled", "expired"}:
                db.execute("COMMIT")
                return dict(order)
            remaining = order["remaining_quantity"]
            if order["side"] == "BUY":
                release = order["reserved_cash"]
                db.execute("UPDATE paper_accounts SET frozen_cash=frozen_cash-? WHERE account_id=?",
                           (release, order["account_id"]))
                db.execute("UPDATE paper_orders SET reserved_cash=0 WHERE order_id=?", (order_id,))
            else:
                release = 0.0
                db.execute("UPDATE paper_positions SET frozen_quantity=frozen_quantity-? WHERE account_id=? AND symbol=?",
                           (remaining, order["account_id"], order["symbol"]))
            db.execute("UPDATE paper_orders SET status='cancelled' WHERE order_id=?", (order_id,))
            self._event(db, order["account_id"], "ORDER_CANCELLED", order_id, 0, remaining,
                        f"cancel:{idempotency_key}", {"order_id": order_id, "released_cash": release})
            db.execute("COMMIT")
        return self.get_order(order_id)

    def get_order(self, order_id: str) -> dict[str, Any]:
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM paper_orders WHERE order_id=?", (order_id,)).fetchone()
        if row is None:
            raise AccountError("订单不存在")
        return dict(row)

    def get_account(self, account_id: str) -> dict[str, Any]:
        with closing(self._connect()) as db:
            account = db.execute("SELECT * FROM paper_accounts WHERE account_id=?", (account_id,)).fetchone()
            if account is None:
                raise AccountError("模拟账户不存在")
            positions = db.execute("SELECT * FROM paper_positions WHERE account_id=? AND quantity>0",
                                   (account_id,)).fetchall()
            events = db.execute("SELECT COUNT(*) AS n FROM paper_ledger_events WHERE account_id=?",
                                (account_id,)).fetchone()["n"]
        return {**dict(account), "positions": [dict(row) for row in positions],
                "ledger_event_count": events}

    def list_fills(self, order_id: str) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            rows = db.execute("SELECT * FROM paper_fills WHERE order_id=? ORDER BY timestamp,fill_id",
                              (order_id,)).fetchall()
        return [dict(row) for row in rows]
