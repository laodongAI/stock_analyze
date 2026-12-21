"""Append-only paper account ledger with idempotent orders and fills."""
from __future__ import annotations

from backend.strategy_v2.application.errors import AccountError, BuyReservationError, IdempotencyConflict

from backend.infrastructure.persistence.sqlite import (
    SQLiteDatabaseTarget,
    execute_schema_transaction,
    strategy_v2_database_path,
)

from contextlib import closing
from datetime import datetime, timezone
import json
import math
import hashlib
from pathlib import Path
import sqlite3
import uuid
from typing import Any, Mapping

from backend.strategy_v2.infrastructure.strategy_repository import canonical_json


class SQLitePaperAccountRepository:
    def __init__(self, database_path: str | None = None) -> None:
        self._database_target = SQLiteDatabaseTarget(
            strategy_v2_database_path(database_path)
        )
        self.database_path = self._database_target.database
        if not self._database_target.is_memory:
            Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def _connect(self) -> sqlite3.Connection:
        return self._database_target.connect(
            timeout=10,
            isolation_level=None,
            busy_timeout_ms=10000,
            foreign_keys=True,
        )


    @staticmethod
    def _apply_fifo_fill(db: sqlite3.Connection, *, fill_id: str, account_id: str,
                         symbol: str, side: str, timestamp: str, quantity: int,
                         price: float, fee: float, execution_sequence: int) -> list[dict[str, Any]]:
        if side == "BUY":
            lot_id = "lot:" + fill_id
            db.execute(
                "INSERT INTO paper_position_lots "
                "(lot_id,account_id,symbol,source_fill_id,opened_at,execution_sequence,"
                "original_quantity,remaining_quantity,unit_cost,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (lot_id, account_id, symbol, fill_id, timestamp, execution_sequence,
                 quantity, quantity, (quantity * price + fee) / quantity, timestamp),
            )
            return []
        if side != "SELL":
            raise AccountError("unsupported FIFO fill side: " + side)
        lots = db.execute(
            "SELECT * FROM paper_position_lots WHERE account_id=? AND symbol=? "
            "AND remaining_quantity>0 ORDER BY execution_sequence,opened_at,lot_id",
            (account_id, symbol),
        ).fetchall()
        remaining = quantity
        remaining_fee = fee
        allocations: list[dict[str, Any]] = []
        for lot in lots:
            if remaining <= 0:
                break
            take = min(remaining, int(lot["remaining_quantity"]))
            exit_fee = remaining_fee if take == remaining else fee * take / quantity
            entry_cost = float(lot["unit_cost"]) * take
            realized = take * price - exit_fee - entry_cost
            db.execute(
                "UPDATE paper_position_lots SET remaining_quantity=remaining_quantity-? WHERE lot_id=?",
                (take, lot["lot_id"]),
            )
            db.execute(
                "INSERT INTO paper_fill_lot_allocations "
                "(allocation_id,fill_id,lot_id,quantity,allocated_entry_cost,"
                "allocated_exit_fee,realized_pnl,created_at) VALUES(?,?,?,?,?,?,?,?)",
                ("allocation:" + fill_id + ":" + lot["lot_id"], fill_id, lot["lot_id"],
                 take, entry_cost, exit_fee, realized, timestamp),
            )
            allocations.append({
                "lot_id": lot["lot_id"], "source_fill_id": lot["source_fill_id"],
                "opened_at": lot["opened_at"], "quantity": take,
                "allocated_entry_cost": entry_cost, "allocated_exit_fee": exit_fee,
                "realized_pnl": realized,
            })
            remaining -= take
            remaining_fee -= exit_fee
        if remaining:
            raise AccountError(
                "FIFO lot quantity insufficient for sell fill " + fill_id + ": short " + str(remaining)
            )
        return allocations

    def initialize(self) -> None:
        with closing(self._connect()) as db:
            def migrate(connection: sqlite3.Connection) -> None:
                order_columns = {
                    row["name"]
                    for row in connection.execute(
                        "PRAGMA table_info(paper_orders)"
                    )
                }
                order_migrations = {
                    "participation_rate": "REAL NOT NULL DEFAULT 0.05",
                    "slippage_bps": "REAL NOT NULL DEFAULT 5.0",
                    "max_wait_bars": "INTEGER NOT NULL DEFAULT 3",
                    "bars_waited": "INTEGER NOT NULL DEFAULT 0",
                    "last_processed_bar_timestamp": "TEXT",
                    "decision_reason_code": "TEXT NOT NULL DEFAULT ''",
                }
                for column, definition in order_migrations.items():
                    if column not in order_columns:
                        connection.execute(
                            f"ALTER TABLE paper_orders ADD COLUMN {column} {definition}"
                        )

                fill_columns = {
                    row["name"]
                    for row in connection.execute(
                        "PRAGMA table_info(paper_fills)"
                    )
                }
                if "execution_sequence" not in fill_columns:
                    connection.execute(
                        "ALTER TABLE paper_fills ADD COLUMN execution_sequence INTEGER"
                    )
                connection.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_paper_fill_execution_sequence "
                    "ON paper_fills(execution_sequence) "
                    "WHERE execution_sequence IS NOT NULL"
                )
                lot_count = int(connection.execute(
                    "SELECT COUNT(*) FROM paper_position_lots"
                ).fetchone()[0])
                if lot_count == 0:
                    legacy_fills = connection.execute(
                        "SELECT f.*,f.rowid AS legacy_rowid,o.account_id,o.symbol,o.side FROM paper_fills f "
                        "JOIN paper_orders o ON o.order_id=f.order_id "
                        "ORDER BY COALESCE(f.execution_sequence,f.rowid),f.timestamp,f.fill_id"
                    ).fetchall()
                    for fill in legacy_fills:
                        sequence = fill["execution_sequence"]
                        if sequence is None:
                            sequence = int(fill["legacy_rowid"])
                        self._apply_fifo_fill(
                            connection, fill_id=fill["fill_id"], account_id=fill["account_id"],
                            symbol=fill["symbol"], side=fill["side"], timestamp=fill["timestamp"],
                            quantity=int(fill["quantity"]), price=float(fill["price"]),
                            fee=float(fill["fee"]), execution_sequence=int(sequence),
                        )

            execute_schema_transaction(
                db,
                """
                CREATE TABLE IF NOT EXISTS paper_accounts(
                  account_id TEXT PRIMARY KEY, name TEXT NOT NULL,
                  cash REAL NOT NULL CHECK(cash>=0),
                  frozen_cash REAL NOT NULL DEFAULT 0 CHECK(frozen_cash>=0),
                  created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS paper_positions(
                  account_id TEXT NOT NULL REFERENCES paper_accounts(account_id),
                  symbol TEXT NOT NULL, quantity INTEGER NOT NULL DEFAULT 0 CHECK(quantity>=0),
                  frozen_quantity INTEGER NOT NULL DEFAULT 0 CHECK(frozen_quantity>=0),
                  average_price REAL NOT NULL DEFAULT 0,
                  PRIMARY KEY(account_id,symbol));
                CREATE TABLE IF NOT EXISTS paper_orders(
                  order_id TEXT PRIMARY KEY,
                  account_id TEXT NOT NULL REFERENCES paper_accounts(account_id),
                  run_id TEXT NOT NULL, snapshot_id TEXT NOT NULL, symbol TEXT NOT NULL,
                  side TEXT NOT NULL, quantity INTEGER NOT NULL,
                  remaining_quantity INTEGER NOT NULL, status TEXT NOT NULL,
                  idempotency_key TEXT NOT NULL UNIQUE, signal_timestamp TEXT NOT NULL,
                  strategy_version TEXT NOT NULL, limit_price REAL NOT NULL,
                  fee_rate REAL NOT NULL, reserved_cash REAL NOT NULL DEFAULT 0,
                  decision_reason_code TEXT NOT NULL DEFAULT '',
                  created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS paper_fills(
                  fill_id TEXT PRIMARY KEY,
                  order_id TEXT NOT NULL REFERENCES paper_orders(order_id),
                  timestamp TEXT NOT NULL, quantity INTEGER NOT NULL, price REAL NOT NULL,
                  fee REAL NOT NULL, idempotency_key TEXT NOT NULL UNIQUE,
                  execution_sequence INTEGER);

                CREATE TABLE IF NOT EXISTS paper_position_lots(
                  lot_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, symbol TEXT NOT NULL,
                  source_fill_id TEXT NOT NULL UNIQUE REFERENCES paper_fills(fill_id),
                  opened_at TEXT NOT NULL, execution_sequence INTEGER NOT NULL,
                  original_quantity INTEGER NOT NULL CHECK(original_quantity>0),
                  remaining_quantity INTEGER NOT NULL CHECK(remaining_quantity>=0),
                  unit_cost REAL NOT NULL CHECK(unit_cost>=0), created_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS idx_paper_position_lots_fifo
                  ON paper_position_lots(account_id,symbol,remaining_quantity,execution_sequence);
                CREATE TRIGGER IF NOT EXISTS paper_position_lot_identity_immutable
                  BEFORE UPDATE OF lot_id,account_id,symbol,source_fill_id,opened_at,
                                   execution_sequence,original_quantity,unit_cost,created_at
                  ON paper_position_lots
                  BEGIN SELECT RAISE(ABORT,'FIFO lot identity and entry cost are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS paper_position_lot_remaining_monotonic
                  BEFORE UPDATE OF remaining_quantity ON paper_position_lots
                  WHEN NEW.remaining_quantity<0 OR NEW.remaining_quantity>OLD.remaining_quantity
                  BEGIN SELECT RAISE(ABORT,'FIFO lot remaining quantity can only decrease'); END;
                CREATE TRIGGER IF NOT EXISTS paper_position_lots_no_delete
                  BEFORE DELETE ON paper_position_lots
                  BEGIN SELECT RAISE(ABORT,'FIFO lots are immutable'); END;
                CREATE TABLE IF NOT EXISTS paper_fill_lot_allocations(
                  allocation_id TEXT PRIMARY KEY,
                  fill_id TEXT NOT NULL REFERENCES paper_fills(fill_id),
                  lot_id TEXT NOT NULL REFERENCES paper_position_lots(lot_id),
                  quantity INTEGER NOT NULL CHECK(quantity>0),
                  allocated_entry_cost REAL NOT NULL,
                  allocated_exit_fee REAL NOT NULL,
                  realized_pnl REAL NOT NULL,
                  created_at TEXT NOT NULL,
                  UNIQUE(fill_id,lot_id));
                CREATE TRIGGER IF NOT EXISTS paper_fill_lot_allocations_no_update
                  BEFORE UPDATE ON paper_fill_lot_allocations
                  BEGIN SELECT RAISE(ABORT,'FIFO allocations are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS paper_fill_lot_allocations_no_delete
                  BEFORE DELETE ON paper_fill_lot_allocations
                  BEGIN SELECT RAISE(ABORT,'FIFO allocations are immutable'); END;

                CREATE TABLE IF NOT EXISTS paper_account_equity_snapshots(
                  snapshot_id TEXT PRIMARY KEY,
                  account_id TEXT NOT NULL REFERENCES paper_accounts(account_id),
                  as_of TEXT NOT NULL,
                  cash REAL NOT NULL CHECK(cash>=0),
                  frozen_cash REAL NOT NULL CHECK(frozen_cash>=0),
                  market_value REAL,
                  equity REAL,
                  peak_equity REAL,
                  drawdown_pct REAL,
                  marks_json TEXT NOT NULL,
                  source_revision TEXT NOT NULL,
                  curve_revision TEXT NOT NULL,
                  quality_status TEXT NOT NULL,
                  created_at TEXT NOT NULL,
                  UNIQUE(account_id,as_of));
                CREATE INDEX IF NOT EXISTS idx_paper_equity_curve
                  ON paper_account_equity_snapshots(account_id,as_of);
                CREATE TRIGGER IF NOT EXISTS paper_equity_snapshots_no_update
                  BEFORE UPDATE ON paper_account_equity_snapshots
                  BEGIN SELECT RAISE(ABORT,'account equity snapshots are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS paper_equity_snapshots_no_delete
                  BEFORE DELETE ON paper_account_equity_snapshots
                  BEGIN SELECT RAISE(ABORT,'account equity snapshots are immutable'); END;
                CREATE TABLE IF NOT EXISTS paper_ledger_events(
                  event_id TEXT PRIMARY KEY, account_id TEXT NOT NULL,
                  event_type TEXT NOT NULL, reference_id TEXT NOT NULL,
                  amount REAL NOT NULL DEFAULT 0, quantity INTEGER NOT NULL DEFAULT 0,
                  idempotency_key TEXT NOT NULL UNIQUE, payload_json TEXT NOT NULL,
                  created_at TEXT NOT NULL);
                CREATE TRIGGER IF NOT EXISTS paper_fills_no_update
                  BEFORE UPDATE ON paper_fills
                  BEGIN SELECT RAISE(ABORT,'paper fills are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS paper_fills_no_delete
                  BEFORE DELETE ON paper_fills
                  BEGIN SELECT RAISE(ABORT,'paper fills are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS paper_ledger_no_update
                  BEFORE UPDATE ON paper_ledger_events
                  BEGIN SELECT RAISE(ABORT,'paper ledger is append-only'); END;
                CREATE TRIGGER IF NOT EXISTS paper_ledger_no_delete
                  BEFORE DELETE ON paper_ledger_events
                  BEGIN SELECT RAISE(ABORT,'paper ledger is append-only'); END;
                CREATE INDEX IF NOT EXISTS idx_paper_orders_run
                  ON paper_orders(run_id,created_at);
                CREATE INDEX IF NOT EXISTS idx_paper_fills_order
                  ON paper_fills(order_id,timestamp);
                CREATE INDEX IF NOT EXISTS idx_paper_orders_pending
                  ON paper_orders(account_id,symbol,status,created_at);
                """,
                migration=migrate,
            )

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

    @staticmethod
    def _buy_reservations(db, account):
        """Reconcile the same pinned ledger view for reads and buy admission."""
        amounts = {}
        for order in db.execute("""
            SELECT symbol,status,quantity,remaining_quantity,limit_price,fee_rate,reserved_cash
            FROM paper_orders WHERE account_id=? AND side='BUY'
            AND (status NOT IN ('cancelled','expired','filled') OR reserved_cash<>0)
        """, (account["account_id"],)):
            qty = order["remaining_quantity"]
            status = order["status"]
            if (type(qty) is not int or type(order["quantity"]) is not int
                    or not order["symbol"] or any(type(order[key]) not in (int, float)
                        for key in ("limit_price", "fee_rate", "reserved_cash"))):
                raise BuyReservationError("DATA_UNAVAILABLE", "在途买单字段异常")
            expected = qty * order["limit_price"] * (1 + order["fee_rate"])
            if (status not in {"open", "partial"} or not 0 < qty <= order["quantity"]
                    or (status == "partial") != (qty < order["quantity"])
                    or order["limit_price"] <= 0 or order["fee_rate"] < 0
                    or not math.isfinite(expected)
                    or not math.isclose(order["reserved_cash"], expected, rel_tol=0, abs_tol=1e-6)):
                raise BuyReservationError("DATA_UNAVAILABLE", "在途买单状态、数量或预留资金异常")
            amounts.setdefault(order["symbol"], []).append(order["reserved_cash"])
        totals = {key: math.fsum(values) for key, values in amounts.items()}
        if not math.isclose(math.fsum(totals.values()), account["frozen_cash"], rel_tol=0, abs_tol=1e-6):
            raise BuyReservationError("DATA_UNAVAILABLE", "冻结资金与在途买单不符")
        return totals

    @staticmethod
    def _assert_worker_fence(db: sqlite3.Connection, worker_fence: Mapping[str, Any] | None) -> None:
        """Validate a worker lease in the same SQLite transaction as a ledger write."""
        if worker_fence is None:
            return
        task_id = str(worker_fence.get("task_id") or "")
        worker_id = str(worker_fence.get("worker_id") or "")
        token = worker_fence.get("fencing_token")
        if not task_id or not worker_id or isinstance(token, bool) or not isinstance(token, int):
            raise AccountError("Paper ledger worker fencing context is invalid")
        row = db.execute(
            """SELECT status,lease_owner,lease_expires_at,fencing_token
               FROM strategy_paper_worker_tasks WHERE task_id=?""", (task_id,),
        ).fetchone()
        if (row is None or row["status"] != "running" or row["lease_owner"] != worker_id
                or int(row["fencing_token"]) != token or not row["lease_expires_at"]):
            raise AccountError("Paper ledger rejected stale worker fencing token")
        expiry = datetime.fromisoformat(row["lease_expires_at"])
        if expiry.tzinfo is None or expiry.astimezone(timezone.utc) <= datetime.now(timezone.utc):
            raise AccountError("Paper ledger rejected expired worker lease")

    def submit_order(self, *, account_id: str, run_id: str, snapshot_id: str,
                     symbol: str, side: str, quantity: int, limit_price: float,
                     fee_rate: float, idempotency_key: str, signal_timestamp: datetime,
                     strategy_version: str, participation_rate: float = 0.05,
                     slippage_bps: float = 5.0, max_wait_bars: int = 3,
                     decision_reason_code: str = '',
                     worker_fence: Mapping[str, Any] | None = None) -> dict[str, Any]:
        numeric = (limit_price, fee_rate, participation_rate, slippage_bps)
        if (side not in {"BUY", "SELL"} or not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) for v in numeric)
                or limit_price <= 0 or fee_rate < 0 or not 0 < participation_rate <= 1
                or slippage_bps < 0 or slippage_bps >= 10000
                or not isinstance(max_wait_bars, int) or isinstance(max_wait_bars, bool) or max_wait_bars < 1):
            raise ValueError("订单参数无效")
        if (not idempotency_key or not run_id or not snapshot_id or not strategy_version
                or not isinstance(decision_reason_code, str)):
            raise ValueError("订单必须绑定幂等键、run、snapshot、策略版本和有效决策原因")
        if signal_timestamp.tzinfo is None:
            raise ValueError("signal_timestamp 必须包含时区")
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            self._assert_worker_fence(db, worker_fence)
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
                        and existing["max_wait_bars"] == max_wait_bars
                        and existing["decision_reason_code"] == decision_reason_code.strip())
                if not same:
                    raise IdempotencyConflict("订单幂等键已被不同订单参数占用")
                db.execute("COMMIT")
                return dict(existing)
            account = db.execute("SELECT * FROM paper_accounts WHERE account_id=?", (account_id,)).fetchone()
            if account is None:
                raise AccountError("模拟账户不存在")
            reserve = 0.0
            if side == "BUY":
                if symbol in self._buy_reservations(db, account):
                    raise BuyReservationError("BUY_ALREADY_PENDING", "同一账户同券已有未结买单")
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
                 participation_rate,slippage_bps,max_wait_bars,bars_waited,last_processed_bar_timestamp,decision_reason_code)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (order_id, account_id, run_id, snapshot_id, symbol, side, quantity, quantity,
                 "open", idempotency_key, signal_timestamp.isoformat(), strategy_version,
                 limit_price, fee_rate, reserve, now, participation_rate, slippage_bps,
                 max_wait_bars, 0, None, decision_reason_code.strip()))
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
                    price: float, fee: float, idempotency_key: str,
                    worker_fence: Mapping[str, Any] | None = None) -> dict[str, Any]:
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
            self._assert_worker_fence(db, worker_fence)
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
                # Release the exact remaining reservation on the last fill. Multiplying
                # then dividing it by the same quantity can leave dust or violate CHECK.
                allocated_reserve = order["reserved_cash"]
                if quantity < order["remaining_quantity"]:
                    allocated_reserve = allocated_reserve * quantity / order["remaining_quantity"]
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
                "SELECT MAX(COALESCE((SELECT MAX(execution_sequence) FROM paper_fills),0),"
                "COALESCE((SELECT MAX(rowid) FROM paper_fills),0))+1"
            ).fetchone()[0])
            db.execute(
                """INSERT INTO paper_fills
                   (fill_id,order_id,timestamp,quantity,price,fee,idempotency_key,execution_sequence)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (fill_id, order_id, timestamp.isoformat(), quantity, price, fee,
                 idempotency_key, execution_sequence),
            )
            fifo_allocations = self._apply_fifo_fill(
                db, fill_id=fill_id, account_id=account_id, symbol=symbol, side=side,
                timestamp=timestamp.isoformat(), quantity=quantity, price=float(price),
                fee=float(fee), execution_sequence=execution_sequence,
            )
            self._event(db, account_id, "FILL_RECORDED", fill_id,
                        -gross - fee if side == "BUY" else gross - fee,
                        quantity if side == "BUY" else -quantity, f"fill-event:{idempotency_key}",
                        {"order_id": order_id, "fill_id": fill_id, "symbol": symbol,
                         "side": side, "price": price, "fee": fee,
                         "fill_timestamp": timestamp.isoformat(),
                         "fill_quantity": quantity, "remaining_quantity": remaining,
                         "order_status": status, "fifo_allocations": fifo_allocations})
            db.execute("COMMIT")
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM paper_fills WHERE fill_id=?", (fill_id,)).fetchone()
        return dict(row)

    def cancel_order(self, order_id: str, *, idempotency_key: str,
                     worker_fence: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if not idempotency_key:
            raise ValueError("cancel idempotency_key 必填")
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            self._assert_worker_fence(db, worker_fence)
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
                            "bar_timestamp": order["last_processed_bar_timestamp"] or order["signal_timestamp"],
                        })
            db.execute("COMMIT")
        return self.get_order(order_id)

    def expire_order(self, order_id: str, *, idempotency_key: str,
                     worker_fence: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if not idempotency_key:
            raise ValueError("expire idempotency_key 必填")
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            self._assert_worker_fence(db, worker_fence)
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
                            "bar_timestamp": order["last_processed_bar_timestamp"] or order["signal_timestamp"],
                        })
            db.execute("COMMIT")
        return self.get_order(order_id)

    def recover_open_orders(self, account_id: str, *, run_id: str | None = None) -> dict[str, Any]:
        """Return restart-safe open orders after reconciling persisted partial fills.

        This is intentionally read-only: it never invents a missing market Bar or
        silently repairs a ledger. The next completed-Bar worker advances each
        returned order using its persisted last_processed_bar_timestamp.
        """
        clauses = ["o.account_id=?", "o.status IN ('open','partial')"]
        params: list[Any] = [account_id]
        if run_id is not None:
            clauses.append("o.run_id=?")
            params.append(run_id)
        with closing(self._connect()) as db:
            account = db.execute(
                "SELECT account_id FROM paper_accounts WHERE account_id=?", (account_id,)
            ).fetchone()
            if account is None:
                raise AccountError("模拟账户不存在")
            rows = db.execute(
                """SELECT o.*,
                   COALESCE((SELECT SUM(f.quantity) FROM paper_fills f
                             WHERE f.order_id=o.order_id),0) AS persisted_filled_quantity,
                   COALESCE((SELECT COUNT(*) FROM paper_fills f
                             WHERE f.order_id=o.order_id),0) AS persisted_fill_count
                   FROM paper_orders o WHERE """ + " AND ".join(clauses)
                + " ORDER BY o.signal_timestamp,o.order_id", params,
            ).fetchall()
        orders = []
        for row in rows:
            item = dict(row)
            expected_filled = int(item["quantity"]) - int(item["remaining_quantity"])
            if int(item["persisted_filled_quantity"]) != expected_filled:
                raise AccountError(
                    "Paper order fill ledger does not reconcile during restart recovery: "
                    + str(item["order_id"])
                )
            if item["status"] == "open" and expected_filled != 0:
                raise AccountError("Paper open order has persisted fills but is not partial")
            if item["status"] == "partial" and not 0 < expected_filled < int(item["quantity"]):
                raise AccountError("Paper partial order fill quantity is inconsistent")
            orders.append(item)
        return {
            "account_id": account_id,
            "run_id": run_id,
            "open_order_count": len(orders),
            "orders": orders,
            "recovery_mode": "resume_on_next_completed_bar",
        }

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

    def mark_order_bar_processed(self, order_id: str, timestamp: datetime, *,
                                 worker_fence: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Advance an order's durable wait counter once per completed market Bar."""
        if not isinstance(timestamp, datetime) or timestamp.tzinfo is None:
            raise ValueError("processed Bar timestamp must be timezone-aware")
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            self._assert_worker_fence(db, worker_fence)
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
            db.execute("BEGIN")
            account = db.execute("SELECT * FROM paper_accounts WHERE account_id=?", (account_id,)).fetchone()
            if account is None:
                raise AccountError("模拟账户不存在")
            try:
                reservations = self._buy_reservations(db, account)
            except BuyReservationError:
                reservations = None
            positions = db.execute("SELECT * FROM paper_positions WHERE account_id=? AND quantity>0",
                                   (account_id,)).fetchall()
            events = db.execute("SELECT COUNT(*) AS n FROM paper_ledger_events WHERE account_id=?",
                                (account_id,)).fetchone()["n"]
        return {**dict(account), "positions": [dict(row) for row in positions],
                "ledger_event_count": events, "buy_reservations": reservations}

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

    def get_reversal_fill_state(self, account_id: str, symbol: str) -> dict[str, Any]:
        """Rebuild reversal exit state from immutable fills; safe across restart/replay."""
        if not account_id or not symbol:
            raise ValueError("account_id and symbol are required")
        with closing(self._connect()) as db:
            rows = db.execute(
                """SELECT f.quantity,o.side,o.decision_reason_code
                   FROM paper_fills f JOIN paper_orders o ON o.order_id=f.order_id
                   WHERE o.account_id=? AND o.symbol=?
                   ORDER BY f.execution_sequence,f.timestamp,f.fill_id""",
                (account_id, symbol),
            ).fetchall()
            position = db.execute(
                "SELECT quantity FROM paper_positions WHERE account_id=? AND symbol=?",
                (account_id, symbol),
            ).fetchone()
        actual_quantity = int(position["quantity"]) if position is not None else 0
        quantity = 0
        first_exit_filled = False
        recovery_complete = True
        for row in rows:
            filled = int(row["quantity"])
            if row["side"] == "BUY":
                quantity += filled
            elif row["side"] == "SELL":
                if filled > quantity:
                    raise AccountError("成交账本卖出数量超过持仓，反转状态不可恢复")
                quantity -= filled
                reason = str(row["decision_reason_code"] or "")
                if quantity > 0 and not reason:
                    # Legacy orders did not persist their signal reason. Do not
                    # guess whether an old partial sell was the first top trim.
                    recovery_complete = False
                if reason == "5M_TOP_REVERSAL_TRIM" and quantity > 0:
                    first_exit_filled = True
                if quantity == 0:
                    first_exit_filled = False
                    recovery_complete = True
            else:
                raise AccountError("成交账本包含未知方向，反转状态不可恢复")
        recovery_complete = recovery_complete and quantity == actual_quantity
        return {
            "position_quantity_from_fills": quantity,
            "first_exit_filled": (
                first_exit_filled if quantity > 0 and recovery_complete
                else False if quantity == 0 and recovery_complete else None
            ),
            "recovered_from_immutable_fills": recovery_complete,
        }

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




    def record_equity_snapshot(self, *, account_id: str, as_of: datetime,
                               cash: float, frozen_cash: float,
                               market_value: float | None,
                               marks: Mapping[str, Mapping[str, Any]],
                               source_revision: str) -> dict[str, Any]:
        if (not account_id or not isinstance(as_of, datetime)
                or as_of.tzinfo is None or as_of.utcoffset() is None):
            raise ValueError("account_id and timezone-aware as_of are required")
        values = (cash, frozen_cash)
        if any(not isinstance(v, (int, float)) or isinstance(v, bool)
               or not math.isfinite(float(v)) or v < 0 for v in values):
            raise ValueError("cash and frozen_cash must be finite non-negative numbers")
        if frozen_cash > cash:
            raise ValueError("frozen_cash cannot exceed cash")
        if market_value is not None and (
            not isinstance(market_value, (int, float)) or isinstance(market_value, bool)
            or not math.isfinite(float(market_value)) or market_value < 0
        ):
            raise ValueError("market_value must be a finite non-negative number or UNKNOWN")
        if not isinstance(marks, Mapping) or not isinstance(source_revision, str) or not source_revision.strip():
            raise ValueError("marks and source_revision are required")
        as_of_text = as_of.astimezone(timezone.utc).isoformat()
        marks_json = canonical_json(marks)
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            account = db.execute(
                "SELECT account_id FROM paper_accounts WHERE account_id=?", (account_id,)
            ).fetchone()
            if account is None:
                raise AccountError("模拟账户不存在")
            existing = db.execute(
                "SELECT * FROM paper_account_equity_snapshots WHERE account_id=? AND as_of=?",
                (account_id, as_of_text),
            ).fetchone()
            if existing is not None:
                same_inputs = (
                    float(existing["cash"]) == float(cash)
                    and float(existing["frozen_cash"]) == float(frozen_cash)
                    and existing["market_value"] == (None if market_value is None else float(market_value))
                    and existing["marks_json"] == marks_json
                    and existing["source_revision"] == source_revision.strip()
                )
                if not same_inputs:
                    raise IdempotencyConflict("同一账户 as_of 的净值快照输入发生变化")
                db.execute("COMMIT")
                return dict(existing)
            latest = db.execute(
                "SELECT * FROM paper_account_equity_snapshots WHERE account_id=? "
                "ORDER BY as_of DESC LIMIT 1", (account_id,),
            ).fetchone()
            if latest is not None and datetime.fromisoformat(as_of_text) < datetime.fromisoformat(latest["as_of"]):
                raise AccountError("账户净值快照时间不能倒退")
            equity = float(cash) + float(market_value) if market_value is not None else None
            prior_peak = None if latest is None else latest["peak_equity"]
            peak = max(float(prior_peak), equity) if equity is not None and prior_peak is not None else equity if equity is not None else prior_peak
            drawdown = (
                max(0.0, (float(peak) - equity) / float(peak) * 100.0)
                if equity is not None and peak is not None and float(peak) > 0 else None
            )
            quality = "valid" if market_value is not None else "degraded"
            revision_payload = {
                "account_id": account_id, "as_of": as_of_text,
                "cash": float(cash), "frozen_cash": float(frozen_cash),
                "market_value": None if market_value is None else float(market_value),
                "equity": equity, "peak_equity": peak, "drawdown_pct": drawdown,
                "marks": json.loads(marks_json), "source_revision": source_revision.strip(),
                "quality_status": quality,
            }
            revision = hashlib.sha256(canonical_json(revision_payload).encode("utf-8")).hexdigest()
            snapshot_id = "equity:" + revision
            db.execute(
                "INSERT INTO paper_account_equity_snapshots "
                "(snapshot_id,account_id,as_of,cash,frozen_cash,market_value,equity,peak_equity,"
                "drawdown_pct,marks_json,source_revision,curve_revision,quality_status,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (snapshot_id, account_id, as_of_text, float(cash), float(frozen_cash),
                 None if market_value is None else float(market_value), equity, peak, drawdown,
                 marks_json, source_revision.strip(), revision, quality, self._now()),
            )
            db.execute("COMMIT")
        return self.get_equity_snapshot(account_id, as_of_text)

    def get_equity_snapshot(self, account_id: str, as_of: str) -> dict[str, Any]:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT * FROM paper_account_equity_snapshots WHERE account_id=? AND as_of=?",
                (account_id, as_of),
            ).fetchone()
        if row is None:
            raise AccountError("账户净值快照不存在")
        return {**dict(row), "marks": json.loads(row["marks_json"])}

    def list_equity_snapshots(self, account_id: str, *, limit: int = 10000) -> list[dict[str, Any]]:
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1 or limit > 100000:
            raise ValueError("limit must be an integer between 1 and 100000")
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM (SELECT * FROM paper_account_equity_snapshots "
                "WHERE account_id=? ORDER BY as_of DESC LIMIT ?) ORDER BY as_of",
                (account_id, limit),
            ).fetchall()
        return [{**dict(row), "marks": json.loads(row["marks_json"])} for row in rows]

    def reconcile_fifo_lots(self, account_id: str) -> dict[str, Any]:
        with closing(self._connect()) as db:
            positions = db.execute(
                "SELECT symbol,quantity FROM paper_positions WHERE account_id=?",
                (account_id,),
            ).fetchall()
            lots = db.execute(
                "SELECT symbol,SUM(remaining_quantity) AS quantity FROM paper_position_lots "
                "WHERE account_id=? GROUP BY symbol", (account_id,),
            ).fetchall()
            fills = db.execute(
                "SELECT f.*,o.symbol,o.side FROM paper_fills f "
                "JOIN paper_orders o ON o.order_id=f.order_id "
                "WHERE o.account_id=? ORDER BY f.execution_sequence,f.timestamp,f.fill_id",
                (account_id,),
            ).fetchall()
            allocations = db.execute(
                "SELECT a.*,l.source_fill_id FROM paper_fill_lot_allocations a "
                "JOIN paper_fills f ON f.fill_id=a.fill_id "
                "JOIN paper_orders o ON o.order_id=f.order_id "
                "JOIN paper_position_lots l ON l.lot_id=a.lot_id "
                "WHERE o.account_id=?", (account_id,),
            ).fetchall()
            buy_lots = db.execute(
                "SELECT l.*,f.quantity AS fill_quantity,f.price AS fill_price,f.fee AS fill_fee "
                "FROM paper_position_lots l JOIN paper_fills f ON f.fill_id=l.source_fill_id "
                "WHERE l.account_id=?", (account_id,),
            ).fetchall()
        differences: list[str] = []
        actual = {row["symbol"]: int(row["quantity"]) for row in positions}
        remaining = {row["symbol"]: int(row["quantity"] or 0) for row in lots}
        for symbol in set(actual) | set(remaining):
            if actual.get(symbol, 0) != remaining.get(symbol, 0):
                differences.append("FIFO_REMAINING_QUANTITY_MISMATCH:" + symbol)
        allocations_by_fill: dict[str, list[dict[str, Any]]] = {}
        for row in allocations:
            allocations_by_fill.setdefault(row["fill_id"], []).append(dict(row))
        for fill in fills:
            if fill["side"] == "SELL":
                rows = allocations_by_fill.get(fill["fill_id"], [])
                if sum(int(row["quantity"]) for row in rows) != int(fill["quantity"]):
                    differences.append("FIFO_SELL_QUANTITY_MISMATCH:" + fill["fill_id"])
                if abs(sum(float(row["allocated_exit_fee"]) for row in rows) - float(fill["fee"])) > 1e-6:
                    differences.append("FIFO_EXIT_FEE_MISMATCH:" + fill["fill_id"])
            elif not any(row["source_fill_id"] == fill["fill_id"] for row in buy_lots):
                differences.append("FIFO_BUY_LOT_MISSING:" + fill["fill_id"])
        for lot in buy_lots:
            expected_unit_cost = (
                int(lot["fill_quantity"]) * float(lot["fill_price"]) + float(lot["fill_fee"])
            ) / int(lot["fill_quantity"])
            if abs(float(lot["unit_cost"]) - expected_unit_cost) > 1e-8:
                differences.append("FIFO_ENTRY_COST_MISMATCH:" + lot["lot_id"])
        return {
            "account_id": account_id,
            "balanced": not differences,
            "differences": differences,
            "position_quantities": actual,
            "fifo_remaining_quantities": remaining,
            "sell_fill_count": sum(1 for fill in fills if fill["side"] == "SELL"),
            "allocation_count": len(allocations),
        }

    def list_position_lots(self, account_id: str, *, symbol: str | None = None) -> list[dict[str, Any]]:
        clauses = ["account_id=?"]
        params: list[Any] = [account_id]
        if symbol is not None:
            clauses.append("symbol=?")
            params.append(symbol)
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM paper_position_lots WHERE " + " AND ".join(clauses)
                + " ORDER BY symbol,execution_sequence,opened_at,lot_id", params,
            ).fetchall()
        return [dict(row) for row in rows]

    def list_fill_lot_allocations(self, account_id: str, *, run_id: str | None = None) -> list[dict[str, Any]]:
        clauses = ["o.account_id=?"]
        params: list[Any] = [account_id]
        if run_id is not None:
            clauses.append("o.run_id=?")
            params.append(run_id)
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT a.*,o.symbol,o.side,o.run_id,o.snapshot_id,l.opened_at,"
                "l.source_fill_id,l.execution_sequence "
                "FROM paper_fill_lot_allocations a "
                "JOIN paper_fills f ON f.fill_id=a.fill_id "
                "JOIN paper_orders o ON o.order_id=f.order_id "
                "JOIN paper_position_lots l ON l.lot_id=a.lot_id "
                "WHERE " + " AND ".join(clauses)
                + " ORDER BY f.timestamp,f.execution_sequence,a.allocation_id",
                params,
            ).fetchall()
        return [dict(row) for row in rows]

    def list_fills(self, order_id: str) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            rows = db.execute("SELECT * FROM paper_fills WHERE order_id=? ORDER BY timestamp,execution_sequence,fill_id",
                              (order_id,)).fetchall()
        return [dict(row) for row in rows]
