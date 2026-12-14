"""Append-only paper account ledger with idempotent orders and fills."""
from __future__ import annotations

from infrastructure.persistence.sqlite import connect_sqlite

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
        return connect_sqlite(
            self.database_path,
            timeout=10,
            isolation_level=None,
            busy_timeout_ms=10000,
            foreign_keys=True,
        )

    def initialize(self) -> None:
        with closing(self._connect()) as db:
            # Keep base DDL, legacy ALTERs, indexes and immutability triggers in
            # one transaction. executescript() implicitly commits in sqlite3,
            # so use individual execute() calls instead.
            db.execute("BEGIN IMMEDIATE")
            try:
                statements = (
                    """CREATE TABLE IF NOT EXISTS paper_accounts(
                      account_id TEXT PRIMARY KEY, name TEXT NOT NULL,
                      cash REAL NOT NULL CHECK(cash>=0),
                      frozen_cash REAL NOT NULL DEFAULT 0 CHECK(frozen_cash>=0),
                      created_at TEXT NOT NULL)""",
                    """CREATE TABLE IF NOT EXISTS paper_positions(
                      account_id TEXT NOT NULL REFERENCES paper_accounts(account_id),
                      symbol TEXT NOT NULL, quantity INTEGER NOT NULL DEFAULT 0 CHECK(quantity>=0),
                      frozen_quantity INTEGER NOT NULL DEFAULT 0 CHECK(frozen_quantity>=0),
                      average_price REAL NOT NULL DEFAULT 0,
                      PRIMARY KEY(account_id,symbol))""",
                    """CREATE TABLE IF NOT EXISTS paper_orders(
                      order_id TEXT PRIMARY KEY,
                      account_id TEXT NOT NULL REFERENCES paper_accounts(account_id),
                      run_id TEXT NOT NULL, snapshot_id TEXT NOT NULL, symbol TEXT NOT NULL,
                      side TEXT NOT NULL, quantity INTEGER NOT NULL,
                      remaining_quantity INTEGER NOT NULL, status TEXT NOT NULL,
                      idempotency_key TEXT NOT NULL UNIQUE, signal_timestamp TEXT NOT NULL,
                      strategy_version TEXT NOT NULL, limit_price REAL NOT NULL,
                      fee_rate REAL NOT NULL, reserved_cash REAL NOT NULL DEFAULT 0,
                      created_at TEXT NOT NULL)""",
                    """CREATE TABLE IF NOT EXISTS paper_fills(
                      fill_id TEXT PRIMARY KEY,
                      order_id TEXT NOT NULL REFERENCES paper_orders(order_id),
                      timestamp TEXT NOT NULL, quantity INTEGER NOT NULL, price REAL NOT NULL,
                      fee REAL NOT NULL, idempotency_key TEXT NOT NULL UNIQUE,
                      execution_sequence INTEGER)""",
                    """CREATE TABLE IF NOT EXISTS paper_ledger_events(
                      event_id TEXT PRIMARY KEY, account_id TEXT NOT NULL,
                      event_type TEXT NOT NULL, reference_id TEXT NOT NULL,
                      amount REAL NOT NULL DEFAULT 0, quantity INTEGER NOT NULL DEFAULT 0,
                      idempotency_key TEXT NOT NULL UNIQUE, payload_json TEXT NOT NULL,
                      created_at TEXT NOT NULL)""",
                )
                for statement in statements:
                    db.execute(statement)

                order_columns = {
                    row["name"] for row in db.execute(
                        "PRAGMA table_info(paper_orders)"
                    ).fetchall()
                }
                migrations = {
                    "participation_rate": "REAL NOT NULL DEFAULT 0.05",
                    "slippage_bps": "REAL NOT NULL DEFAULT 5.0",
                    "max_wait_bars": "INTEGER NOT NULL DEFAULT 3",
                    "bars_waited": "INTEGER NOT NULL DEFAULT 0",
                    "last_processed_bar_timestamp": "TEXT",
                }
                for column, definition in migrations.items():
                    if column not in order_columns:
                        db.execute(
                            f"ALTER TABLE paper_orders ADD COLUMN {column} {definition}"
                        )

                fill_columns = {
                    row["name"] for row in db.execute(
                        "PRAGMA table_info(paper_fills)"
                    ).fetchall()
                }
                if "execution_sequence" not in fill_columns:
                    db.execute(
                        "ALTER TABLE paper_fills ADD COLUMN execution_sequence INTEGER"
                    )

                db.execute("""CREATE TRIGGER IF NOT EXISTS paper_fills_no_update
                    BEFORE UPDATE ON paper_fills
                    BEGIN SELECT RAISE(ABORT,'paper fills are immutable'); END""")
                db.execute("""CREATE TRIGGER IF NOT EXISTS paper_fills_no_delete
                    BEFORE DELETE ON paper_fills
                    BEGIN SELECT RAISE(ABORT,'paper fills are immutable'); END""")
                db.execute("""CREATE TRIGGER IF NOT EXISTS paper_ledger_no_update
                    BEFORE UPDATE ON paper_ledger_events
                    BEGIN SELECT RAISE(ABORT,'paper ledger is append-only'); END""")
                db.execute("""CREATE TRIGGER IF NOT EXISTS paper_ledger_no_delete
                    BEFORE DELETE ON paper_ledger_events
                    BEGIN SELECT RAISE(ABORT,'paper ledger is append-only'); END""")
                db.execute(
                    "CREATE INDEX IF NOT EXISTS idx_paper_orders_run "
                    "ON paper_orders(run_id,created_at)"
                )
                db.execute(
                    "CREATE INDEX IF NOT EXISTS idx_paper_fills_order "
                    "ON paper_fills(order_id,timestamp)"
                )
                db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS uq_paper_fill_execution_sequence
                    ON paper_fills(execution_sequence) WHERE execution_sequence IS NOT NULL""")
                db.execute("""CREATE INDEX IF NOT EXISTS idx_paper_orders_pending
                    ON paper_orders(account_id,symbol,status,created_at)""")
                db.execute("COMMIT")
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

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
                     strategy_version: str, participation_rate: float = 0.05,
                     slippage_bps: float = 5.0, max_wait_bars: int = 3) -> dict[str, Any]:
        numeric = (limit_price, fee_rate, participation_rate, slippage_bps)
        if (side not in {"BUY", "SELL"} or not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) for v in numeric)
                or limit_price <= 0 or fee_rate < 0 or not 0 < participation_rate <= 1
                or slippage_bps < 0 or slippage_bps >= 10000
                or not isinstance(max_wait_bars, int) or isinstance(max_wait_bars, bool) or max_wait_bars < 1):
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
                        and existing["limit_price"] == limit_price
                        and existing["fee_rate"] == fee_rate
                        and existing["signal_timestamp"] == signal_timestamp.isoformat()
                        and existing["strategy_version"] == strategy_version
                        and existing["participation_rate"] == participation_rate
                        and existing["slippage_bps"] == slippage_bps
                        and existing["max_wait_bars"] == max_wait_bars)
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
                 status,idempotency_key,signal_timestamp,strategy_version,limit_price,fee_rate,reserved_cash,created_at,
                 participation_rate,slippage_bps,max_wait_bars,bars_waited,last_processed_bar_timestamp)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (order_id, account_id, run_id, snapshot_id, symbol, side, quantity, quantity,
                 "open", idempotency_key, signal_timestamp.isoformat(), strategy_version,
                 limit_price, fee_rate, reserve, now, participation_rate, slippage_bps,
                 max_wait_bars, 0, None))
            self._event(db, account_id, "ORDER_SUBMITTED", order_id, 0,
                        quantity if side == "SELL" else 0, f"order:{idempotency_key}",
                        {"order_id": order_id, "symbol": symbol, "side": side,
                         "quantity": quantity, "remaining_quantity": quantity,
                         "snapshot_id": snapshot_id, "strategy_version": strategy_version,
                         "signal_timestamp": signal_timestamp.isoformat(),
                         "reserved_cash": reserve, "status": "open"})
            db.execute("COMMIT")
        return self.get_order(order_id)

    def record_fill(self, *, order_id: str, timestamp: datetime, quantity: int,
                    price: float, fee: float, idempotency_key: str) -> dict[str, Any]:
        numeric = (price, fee)
        if (
            not isinstance(timestamp, datetime) or timestamp.tzinfo is None
            or not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0
            or not isinstance(idempotency_key, str) or not idempotency_key.strip()
            or not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                       and math.isfinite(float(v)) for v in numeric)
            or price <= 0 or fee < 0
        ):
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
            signal_time = datetime.fromisoformat(order["signal_timestamp"])
            if timestamp <= signal_time:
                raise AccountError("成交时间必须晚于信号 Bar 时间")
            if quantity > order["remaining_quantity"]:
                raise AccountError("成交数量超过订单剩余数量")
            if order["side"] == "BUY" and price > order["limit_price"] + 1e-8:
                raise AccountError("买入成交价超过订单价格上限")
            if order["side"] == "SELL" and price < order["limit_price"] - 1e-8:
                raise AccountError("卖出成交价低于订单价格下限")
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
            execution_sequence = int(db.execute(
                "SELECT COALESCE(MAX(execution_sequence),0)+1 FROM paper_fills"
            ).fetchone()[0])
            db.execute(
                """INSERT INTO paper_fills
                   (fill_id,order_id,timestamp,quantity,price,fee,idempotency_key,execution_sequence)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (fill_id, order_id, timestamp.isoformat(), quantity, price, fee,
                 idempotency_key, execution_sequence),
            )
            self._event(db, account_id, "FILL_RECORDED", fill_id,
                        -gross - fee if side == "BUY" else gross - fee,
                        quantity if side == "BUY" else -quantity, f"fill-event:{idempotency_key}",
                        {"order_id": order_id, "fill_id": fill_id, "symbol": symbol,
                         "side": side, "price": price, "fee": fee,
                         "fill_timestamp": timestamp.isoformat(),
                         "fill_quantity": quantity, "remaining_quantity": remaining,
                         "order_status": status})
            db.execute("COMMIT")
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM paper_fills WHERE fill_id=?", (fill_id,)).fetchone()
        return dict(row)

    def cancel_order(self, order_id: str, *, idempotency_key: str) -> dict[str, Any]:
        if not idempotency_key:
            raise ValueError("cancel idempotency_key 必填")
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
                        f"cancel:{idempotency_key}", {
                            "order_id": order_id, "symbol": order["symbol"], "side": order["side"],
                            "remaining_quantity": remaining, "released_cash": release,
                            "terminal_status": "cancelled",
                        })
            db.execute("COMMIT")
        return self.get_order(order_id)

    def expire_order(self, order_id: str, *, idempotency_key: str) -> dict[str, Any]:
        if not idempotency_key:
            raise ValueError("expire idempotency_key 必填")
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
            db.execute("UPDATE paper_orders SET status='expired' WHERE order_id=?", (order_id,))
            self._event(db, order["account_id"], "ORDER_EXPIRED", order_id, 0, remaining,
                        f"expire:{idempotency_key}", {
                            "order_id": order_id, "symbol": order["symbol"], "side": order["side"],
                            "remaining_quantity": remaining, "released_cash": release,
                            "terminal_status": "expired",
                        })
            db.execute("COMMIT")
        return self.get_order(order_id)

    def list_open_orders(self, account_id: str, *, run_id: str | None = None,
                         symbol: str | None = None) -> list[dict[str, Any]]:
        """Return durable open/partial orders for recovery after process restart."""
        clauses = ["account_id=?", "status IN ('open','partial')"]
        params: list[Any] = [account_id]
        if run_id is not None:
            clauses.append("run_id=?")
            params.append(run_id)
        if symbol is not None:
            clauses.append("symbol=?")
            params.append(symbol)
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM paper_orders WHERE " + " AND ".join(clauses) +
                " ORDER BY created_at,order_id", params,
            ).fetchall()
        return [dict(row) for row in rows]

    def mark_order_bar_processed(self, order_id: str, timestamp: datetime) -> dict[str, Any]:
        """Advance an order's durable wait counter once per completed market Bar."""
        if not isinstance(timestamp, datetime) or timestamp.tzinfo is None:
            raise ValueError("processed Bar timestamp must be timezone-aware")
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            order = db.execute("SELECT * FROM paper_orders WHERE order_id=?", (order_id,)).fetchone()
            if order is None:
                raise AccountError("订单不存在")
            if order["status"] not in {"open", "partial"}:
                db.execute("COMMIT")
                return dict(order)
            signal_timestamp = datetime.fromisoformat(order["signal_timestamp"])
            if timestamp <= signal_timestamp:
                raise AccountError("等待计数只能推进到信号之后的 Bar")
            last = order["last_processed_bar_timestamp"]
            if last is not None:
                last_timestamp = datetime.fromisoformat(last)
                if timestamp < last_timestamp:
                    raise AccountError("订单 Bar 推进时间不能倒退")
                if timestamp == last_timestamp:
                    db.execute("COMMIT")
                    return dict(order)
            waited = int(order["bars_waited"]) + 1
            db.execute("UPDATE paper_orders SET bars_waited=?,last_processed_bar_timestamp=? WHERE order_id=?",
                       (waited, timestamp.isoformat(), order_id))
            self._event(
                db, order["account_id"], "ORDER_BAR_PROCESSED", order_id, 0, waited,
                f"order-bar:{order_id}:{timestamp.isoformat()}",
                {"bars_waited": waited, "max_wait_bars": order["max_wait_bars"],
                 "bar_timestamp": timestamp.isoformat()},
            )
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

    def reconcile_account(self, account_id: str) -> dict[str, Any]:
        """Rebuild balances/positions from immutable fills and open order reservations."""
        with closing(self._connect()) as db:
            account = db.execute("SELECT * FROM paper_accounts WHERE account_id=?", (account_id,)).fetchone()
            if account is None:
                raise AccountError("模拟账户不存在")
            opening = db.execute("""SELECT amount FROM paper_ledger_events
                WHERE account_id=? AND event_type='ACCOUNT_OPENED' ORDER BY created_at LIMIT 1""",
                (account_id,)).fetchone()
            if opening is None:
                raise AccountError("账户缺少初始资金账本事件")
            fills = db.execute("""SELECT f.*,o.side,o.symbol FROM paper_fills f
                JOIN paper_orders o ON o.order_id=f.order_id
                WHERE o.account_id=? ORDER BY f.timestamp,f.execution_sequence,f.fill_id""", (account_id,)).fetchall()
            all_orders = db.execute(
                "SELECT * FROM paper_orders WHERE account_id=?", (account_id,)
            ).fetchall()
            open_orders = [row for row in all_orders if row["status"] in {"open", "partial"}]
            actual_positions = db.execute("SELECT * FROM paper_positions WHERE account_id=?",
                                          (account_id,)).fetchall()
            ledger_events = db.execute(
                "SELECT * FROM paper_ledger_events WHERE account_id=? ORDER BY created_at,event_id",
                (account_id,),
            ).fetchall()

        differences: list[str] = []
        opening_amount = opening["amount"]
        opening_amount_valid = (
            isinstance(opening_amount, (int, float))
            and not isinstance(opening_amount, bool)
            and math.isfinite(float(opening_amount))
            and float(opening_amount) > 0
        )
        if not opening_amount_valid:
            differences.append("ACCOUNT_OPEN_AMOUNT_INVALID")
        expected_cash = float(opening_amount) if opening_amount_valid else 0.0
        expected_positions: dict[str, dict[str, float]] = {}
        for fill in fills:
            gross = fill["quantity"] * fill["price"]
            if fill["side"] == "BUY":
                expected_cash -= gross + fill["fee"]
                state = expected_positions.setdefault(fill["symbol"], {"quantity": 0, "cost": 0.0})
                state["quantity"] += fill["quantity"]
                state["cost"] += gross + fill["fee"]
            else:
                expected_cash += gross - fill["fee"]
                state = expected_positions.setdefault(fill["symbol"], {"quantity": 0, "cost": 0.0})
                average = state["cost"] / state["quantity"] if state["quantity"] else 0.0
                state["quantity"] -= fill["quantity"]
                state["cost"] -= average * fill["quantity"]
        expected_frozen_cash = sum(
            row["reserved_cash"] for row in open_orders if row["side"] == "BUY"
        )
        expected_frozen_positions: dict[str, int] = {}
        for row in open_orders:
            if row["side"] == "SELL":
                expected_frozen_positions[row["symbol"]] = (
                    expected_frozen_positions.get(row["symbol"], 0) + row["remaining_quantity"]
                )
        actual_by_symbol = {row["symbol"]: row for row in actual_positions}
        def numeric_matches(actual: Any, expected: float, tolerance: float = 1e-6) -> bool:
            if (
                isinstance(actual, bool) or not isinstance(actual, (int, float))
                or isinstance(expected, bool) or not isinstance(expected, (int, float))
            ):
                return False
            value, target = float(actual), float(expected)
            return math.isfinite(value) and math.isfinite(target) and abs(value - target) <= tolerance

        event_rows = []
        for row in ledger_events:
            event = dict(row)
            try:
                payload = json.loads(event["payload_json"])
                if not isinstance(payload, dict):
                    raise ValueError("ledger payload must be a JSON object")
            except (TypeError, ValueError, json.JSONDecodeError):
                payload = {}
                differences.append(f"LEDGER_EVENT_PAYLOAD_INVALID:{event['event_id']}")
            event["payload"] = payload
            event_rows.append(event)
        opening_events = [row for row in event_rows if row["event_type"] == "ACCOUNT_OPENED"]
        if len(opening_events) != 1:
            differences.append("ACCOUNT_OPEN_EVENT_COUNT_MISMATCH")
        elif (
            opening_events[0]["reference_id"] != account_id
            or not numeric_matches(
                opening_events[0]["payload"].get("starting_cash"), opening_events[0]["amount"]
            )
            or not numeric_matches(
                opening_events[0]["amount"],
                float(opening_events[0]["payload"].get("starting_cash", 0))
                if isinstance(opening_events[0]["payload"].get("starting_cash"), (int, float))
                and not isinstance(opening_events[0]["payload"].get("starting_cash"), bool)
                else float("nan"),
            )
        ):
            differences.append("ACCOUNT_OPEN_EVENT_PAYLOAD_MISMATCH")
        fill_rows_by_id = {row["fill_id"]: row for row in fills}
        fill_events_by_id: dict[str, list[dict[str, Any]]] = {}
        for event in event_rows:
            if event["event_type"] == "FILL_RECORDED":
                fill_events_by_id.setdefault(event["reference_id"], []).append(event)
        for fill_id, fill in fill_rows_by_id.items():
            linked = fill_events_by_id.get(fill_id, [])
            if len(linked) != 1:
                differences.append(f"FILL_EVENT_COUNT_MISMATCH:{fill_id}")
                continue
            payload = linked[0]["payload"]
            expected_amount = (
                -(fill["quantity"] * fill["price"]) - fill["fee"]
                if fill["side"] == "BUY"
                else fill["quantity"] * fill["price"] - fill["fee"]
            )
            expected_event_quantity = fill["quantity"] if fill["side"] == "BUY" else -fill["quantity"]
            if (
                payload.get("fill_id") != fill_id
                or payload.get("order_id") != fill["order_id"]
                or payload.get("symbol") != fill["symbol"]
                or payload.get("side") != fill["side"]
                or payload.get("fill_quantity") != fill["quantity"]
                or payload.get("price") != fill["price"]
                or payload.get("fee") != fill["fee"]
                or payload.get("fill_timestamp") != fill["timestamp"]
                or linked[0]["quantity"] != expected_event_quantity
                or not numeric_matches(linked[0]["amount"], expected_amount)
            ):
                differences.append(f"FILL_EVENT_PAYLOAD_MISMATCH:{fill_id}")
        for fill_id in set(fill_events_by_id) - set(fill_rows_by_id):
            differences.append(f"ORPHAN_FILL_EVENT:{fill_id}")
        order_ids = {row["order_id"] for row in all_orders}
        for event in event_rows:
            if event["event_type"] in {"ORDER_SUBMITTED", "ORDER_CANCELLED", "ORDER_EXPIRED"} and event["reference_id"] not in order_ids:
                differences.append(f"ORPHAN_ORDER_EVENT:{event['event_id']}")
        for order in all_orders:
            order_id = order["order_id"]
            submitted = [
                row for row in event_rows
                if row["event_type"] == "ORDER_SUBMITTED" and row["reference_id"] == order_id
            ]
            if len(submitted) != 1:
                differences.append(f"ORDER_SUBMITTED_EVENT_COUNT_MISMATCH:{order_id}")
            elif (
                submitted[0]["payload"].get("order_id") != order_id
                or submitted[0]["payload"].get("symbol") != order["symbol"]
                or submitted[0]["payload"].get("side") != order["side"]
                or submitted[0]["payload"].get("quantity") != order["quantity"]
                or submitted[0]["payload"].get("snapshot_id") != order["snapshot_id"]
                or submitted[0]["payload"].get("strategy_version") != order["strategy_version"]
                or submitted[0]["payload"].get("signal_timestamp") != order["signal_timestamp"]
            ):
                differences.append(f"ORDER_SUBMITTED_EVENT_PAYLOAD_MISMATCH:{order_id}")
            for status, event_type in (("cancelled", "ORDER_CANCELLED"), ("expired", "ORDER_EXPIRED")):
                terminal = [
                    row for row in event_rows
                    if row["event_type"] == event_type and row["reference_id"] == order_id
                ]
                expected_count = 1 if order["status"] == status else 0
                if len(terminal) != expected_count:
                    differences.append(f"{event_type}_EVENT_COUNT_MISMATCH:{order_id}")
                elif expected_count == 1:
                    terminal_event = terminal[0]
                    payload = terminal_event["payload"]
                    released_cash = payload.get("released_cash")
                    expected_released_cash = (
                        order["remaining_quantity"] * order["limit_price"] * (1.0 + order["fee_rate"])
                        if order["side"] == "BUY" else 0.0
                    )
                    if (
                        payload.get("order_id") != order_id
                        or payload.get("symbol") != order["symbol"]
                        or payload.get("side") != order["side"]
                        or payload.get("terminal_status") != status
                        or payload.get("remaining_quantity") != order["remaining_quantity"]
                        or terminal_event["quantity"] != order["remaining_quantity"]
                        or not numeric_matches(terminal_event["amount"], 0.0)
                        or isinstance(released_cash, bool)
                        or not isinstance(released_cash, (int, float))
                        or not math.isfinite(float(released_cash))
                        or released_cash < 0
                        or not numeric_matches(released_cash, expected_released_cash)
                    ):
                        differences.append(f"{event_type}_EVENT_PAYLOAD_MISMATCH:{order_id}")
            processed = [
                row for row in event_rows
                if row["event_type"] == "ORDER_BAR_PROCESSED" and row["reference_id"] == order_id
            ]
            if len(processed) != int(order["bars_waited"]):
                differences.append(f"ORDER_BAR_EVENT_COUNT_MISMATCH:{order_id}")
        if abs(expected_cash - account["cash"]) > 1e-6:
            differences.append("CASH_MISMATCH")
        if abs(expected_frozen_cash - account["frozen_cash"]) > 1e-6:
            differences.append("FROZEN_CASH_MISMATCH")
        for symbol in set(expected_positions) | set(actual_by_symbol) | set(expected_frozen_positions):
            expected = expected_positions.get(symbol, {"quantity": 0, "cost": 0.0})
            actual = actual_by_symbol.get(symbol)
            actual_qty = 0 if actual is None else actual["quantity"]
            actual_frozen = 0 if actual is None else actual["frozen_quantity"]
            actual_avg = 0.0 if actual is None else actual["average_price"]
            expected_qty = int(expected["quantity"])
            expected_avg = expected["cost"] / expected_qty if expected_qty > 0 else 0.0
            if expected_qty != actual_qty or expected_frozen_positions.get(symbol, 0) != actual_frozen:
                differences.append(f"POSITION_QUANTITY_MISMATCH:{symbol}")
            if expected_qty > 0 and abs(expected_avg - actual_avg) > 1e-6:
                differences.append(f"POSITION_COST_MISMATCH:{symbol}")
        return {
            "account_id": account_id,
            "balanced": not differences,
            "differences": differences,
            "expected": {"cash": expected_cash, "frozen_cash": expected_frozen_cash,
                         "positions": {key: {"quantity": int(value["quantity"]),
                            "average_price": value["cost"] / value["quantity"] if value["quantity"] > 0 else 0.0,
                            "frozen_quantity": expected_frozen_positions.get(key, 0)}
                            for key, value in expected_positions.items()}},
            "actual": {"cash": account["cash"], "frozen_cash": account["frozen_cash"],
                       "positions": {key: {"quantity": row["quantity"], "average_price": row["average_price"],
                           "frozen_quantity": row["frozen_quantity"]}
                           for key, row in actual_by_symbol.items()}},
        }

    def list_account_orders(self, account_id: str, *, run_id: str | None = None) -> list[dict[str, Any]]:
        clauses = ["account_id=?"]
        params: list[Any] = [account_id]
        if run_id is not None:
            clauses.append("run_id=?")
            params.append(run_id)
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM paper_orders WHERE " + " AND ".join(clauses)
                + " ORDER BY signal_timestamp,order_id", params,
            ).fetchall()
        return [dict(row) for row in rows]

    def list_account_events(
        self, account_id: str, *, run_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return immutable ledger events, optionally scoped to a backtest run."""
        query = """SELECT e.*,o.run_id,o.snapshot_id,o.symbol,o.side
                   FROM paper_ledger_events e
                   LEFT JOIN paper_orders o
                     ON o.order_id=e.reference_id
                     OR o.order_id=json_extract(e.payload_json,'$.order_id')
                   WHERE e.account_id=?"""
        params: list[Any] = [account_id]
        if run_id is not None:
            query += " AND o.run_id=?"
            params.append(run_id)
        query += " ORDER BY e.created_at,e.event_id"
        with closing(self._connect()) as db:
            rows = db.execute(query, params).fetchall()
        return [
            {
                **dict(row),
                "occurred_at": row["created_at"],
                "payload": json.loads(row["payload_json"]),
            }
            for row in rows
        ]

    def list_account_fills(
        self, account_id: str, *, run_id: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["o.account_id=?"]
        params: list[Any] = [account_id]
        if run_id is not None:
            clauses.append("o.run_id=?")
            params.append(run_id)
        with closing(self._connect()) as db:
            rows = db.execute(
                """SELECT f.*,o.symbol,o.side,o.run_id,o.snapshot_id
                   FROM paper_fills f JOIN paper_orders o ON o.order_id=f.order_id
                   WHERE """ + " AND ".join(clauses)
                + " ORDER BY f.timestamp,f.execution_sequence,f.fill_id",
                params,
            ).fetchall()
        return [dict(row) for row in rows]

    def list_fills(self, order_id: str) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            rows = db.execute("SELECT * FROM paper_fills WHERE order_id=? ORDER BY timestamp,execution_sequence,fill_id",
                              (order_id,)).fetchall()
        return [dict(row) for row in rows]
