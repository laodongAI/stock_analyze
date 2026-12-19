# -*- coding: utf-8 -*-
"""Infrastructure persistence adapter for independent manual-paper accounts."""
from __future__ import annotations

import json
import math
import uuid
from datetime import datetime, timezone

import pandas as pd
from typing import Any

from stock_analysis import store
from stock_analysis.config import BOND_COST
from infrastructure.repositories.fusion_paper_ledger import FusionPaperLedgerRepository, ensure_schema as ensure_fusion_paper_schema
from infrastructure.persistence.sqlite.transactions import execute_schema_transaction
from infrastructure.repositories.manual_paper_stop_protection import ManualPaperStopProtectionRepository


class ManualPaperLedgerRepository:
    """V1 manual account SQL and atomic cash/position reservation operations."""

    def __init__(self, connection_factory=None, stop_protection_repository=None) -> None:
        self._connection_factory = connection_factory or (lambda: store.connect())
        self._stop_protection_repository = stop_protection_repository or ManualPaperStopProtectionRepository()

    def ensure_schema(self) -> None:
        ensure_fusion_paper_schema(connection_factory=self._connection_factory)
        conn = self._connection_factory()
        execute_schema_transaction(conn, """
            CREATE TABLE IF NOT EXISTS fusion_manual_stop_event (
                event_id TEXT PRIMARY KEY,
                stop_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                occurred_at TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                acknowledged_at TEXT,
                UNIQUE(stop_id,event_type,occurred_at)
            );
            CREATE INDEX IF NOT EXISTS idx_manual_stop_event_pending
                ON fusion_manual_stop_event(acknowledged_at,created_at);
            CREATE TABLE IF NOT EXISTS fusion_manual_order_event (
                event_id TEXT PRIMARY KEY,
                order_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                occurred_at TEXT NOT NULL,
                status TEXT NOT NULL,
                requested_quantity INTEGER NOT NULL,
                filled_quantity INTEGER NOT NULL,
                remaining_quantity INTEGER NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                payload_json TEXT NOT NULL,
                FOREIGN KEY(order_id) REFERENCES fusion_manual_order(order_id)
            );
            CREATE INDEX IF NOT EXISTS idx_manual_order_event_time
                ON fusion_manual_order_event(order_id,occurred_at,event_id);
            CREATE TRIGGER IF NOT EXISTS fusion_manual_order_event_no_update
                BEFORE UPDATE ON fusion_manual_order_event
                BEGIN SELECT RAISE(ABORT,'manual paper order events are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS fusion_manual_order_event_no_delete
                BEFORE DELETE ON fusion_manual_order_event
                BEGIN SELECT RAISE(ABORT,'manual paper order events are immutable'); END;
        """)

    def _finite(self, value: Any, label: str, minimum: float = 0.0) -> float:
        if isinstance(value, bool):
            raise ValueError(f"{label}必须是有效数字")
        return FusionPaperLedgerRepository._finite(value, label, minimum)

    @staticmethod
    def _utc_event_timestamp(value: str) -> str:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            from zoneinfo import ZoneInfo
            parsed = parsed.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        return parsed.astimezone(timezone.utc).isoformat()

    @staticmethod
    def _record_order_event(
        conn, order_id: str, event_type: str, occurred_at: str, status: str,
        requested_quantity: int, filled_quantity: int, reason: str = "",
        payload: dict | None = None,
    ) -> str:
        event_id = uuid.uuid4().hex
        requested, filled = int(requested_quantity), int(filled_quantity)
        if requested <= 0 or filled < 0 or filled > requested:
            raise ValueError("manual order lifecycle quantities do not reconcile")
        conn.execute(
            """INSERT INTO fusion_manual_order_event
               (event_id,order_id,event_type,occurred_at,status,requested_quantity,
                filled_quantity,remaining_quantity,reason,payload_json)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (event_id, str(order_id), str(event_type), str(occurred_at), str(status),
             requested, filled, requested - filled, str(reason or ""),
             json.dumps(payload or {}, ensure_ascii=False, sort_keys=True,
                        separators=(",", ":"), allow_nan=False)),
        )
        return event_id

    def list_orders(self, account_id: str | None = None, limit: int = 200) -> dict:
        self.ensure_schema()
        limit = max(1, min(int(limit), 500))
        sql = """SELECT order_id,account_id,code,side,order_type,limit_price,
                        requested_quantity,filled_quantity,reserved_cash,reserved_quantity,
                        stop_price,risk_amount,risk_pct,status,signal_at,expires_at,reason,created_at,updated_at
                 FROM fusion_manual_order"""
        args = []
        if account_id:
            sql += " WHERE account_id=?"
            args.append(account_id)
        conn = self._connection_factory()
        rows = conn.execute(sql + " ORDER BY created_at DESC LIMIT ?", args + [limit]).fetchall()
        fields = (
            "order_id", "account_id", "code", "side", "order_type", "limit_price",
            "requested_quantity", "filled_quantity", "reserved_cash", "reserved_quantity",
            "stop_price", "risk_amount", "risk_pct", "status", "signal_at", "expires_at",
            "reason", "created_at", "updated_at",
        )
        orders = [dict(zip(fields, row)) for row in rows]
        order_ids = [order["order_id"] for order in orders]
        stop_by_order = {}
        if order_ids:
            placeholders = ",".join("?" for _ in order_ids)
            stop_rows = conn.execute(
                f"""SELECT parent_order_id,status,requested_quantity,filled_quantity,triggered_at
                    FROM fusion_manual_stop WHERE parent_order_id IN ({placeholders})""",
                order_ids,
            ).fetchall()
            stop_by_order = {row[0]: row[1:] for row in stop_rows}
        for order in orders:
            stop = stop_by_order.get(order["order_id"])
            order["stop_status"] = stop[0] if stop else (
                "waiting_buy_fill" if order["stop_price"] is not None else None
            )
            order["stop_requested_quantity"] = int(stop[1]) if stop else 0
            order["stop_filled_quantity"] = int(stop[2]) if stop else 0
            order["stop_triggered_at"] = stop[3] if stop else None
        return {"orders": orders}

    def _buy_risk_assessment(self, conn, account_id: str, code: str, limit_price: float,
                             stop_price: float, quantity: int) -> dict:
        from domains.trading.manual_paper_risk import assess_manual_buy_risk, manual_reservations

        account = conn.execute(
            "SELECT available_cash,frozen_cash FROM fusion_manual_account WHERE account_id=?",
            (account_id,),
        ).fetchone()
        if not account:
            raise ValueError("模拟账户不存在")
        positions = conn.execute(
            "SELECT code,quantity,last_price FROM fusion_manual_position WHERE account_id=? AND quantity<>0",
            (account_id,),
        ).fetchall()
        orders = conn.execute(
            """SELECT code,limit_price,stop_price,requested_quantity,filled_quantity,reserved_cash,status
               FROM fusion_manual_order WHERE account_id=? AND side='BUY'
               AND (status IS NULL OR status NOT IN ('filled','cancelled','expired','rejected')
                    OR reserved_cash IS NULL OR ABS(reserved_cash)>0.000001)""",
            (account_id,),
        ).fetchall()
        stops = conn.execute(
            """SELECT s.status,s.requested_quantity,s.filled_quantity,s.stop_price,o.limit_price,o.filled_quantity
               FROM fusion_manual_stop s LEFT JOIN fusion_manual_order o
                 ON o.order_id=s.parent_order_id AND o.account_id=s.account_id AND o.code=s.code AND o.side='BUY'
               WHERE s.account_id=? AND s.code=? AND (s.status IS NULL OR s.status NOT IN ('filled','cancelled'))""",
            (account_id, code),
        ).fetchall()
        try:
            assessment, pending, protected = manual_reservations(
                code=code, available_cash=account[0], frozen_cash=account[1],
                positions=positions, orders=orders, stops=stops,
                commission_rate=BOND_COST.commission, slippage_rate=BOND_COST.slippage,
            )
        except ValueError as exc:
            raise ValueError(f"DATA_UNAVAILABLE，无法核实风险预留，{exc}") from exc
        result = assess_manual_buy_risk(
            equity=assessment.equity, pending_risk=pending, protected_risk=protected,
            limit_price=limit_price,
            stop_price=stop_price,
            quantity=quantity,
            commission_rate=BOND_COST.commission,
            slippage_rate=BOND_COST.slippage,
        )

        return {**result, "account_risk": assessment.evidence()}

    def create_order(self, account_id: str, code: str, side: str, limit_price: float,
                     quantity: int, signal_at: str, expires_at: str, reason: str = "",
                     stop_price: float | None = None) -> dict:
        self.ensure_schema()
        code, side = str(code).strip(), str(side).upper().strip()
        if not code.isdigit() or len(code) != 6:
            raise ValueError("转债代码必须是6位数字")
        if side not in ("BUY", "SELL"):
            raise ValueError("委托方向仅支持BUY/SELL")
        price = self._finite(limit_price, "委托价格", 0.01)
        qty = quantity
        if type(qty) is not int or qty < 10 or qty % 10:
            raise ValueError("委托数量必须是10张的整数倍")
        import pandas as pd
        signal_ts = pd.Timestamp(signal_at)
        expiry_ts = pd.Timestamp(expires_at)
        if signal_ts.tzinfo is None:
            signal_ts = signal_ts.tz_localize("Asia/Shanghai")
        if expiry_ts.tzinfo is None:
            expiry_ts = expiry_ts.tz_localize("Asia/Shanghai")
        if expiry_ts <= signal_ts:
            raise ValueError("委托失效时间必须晚于信号时间")
        now = datetime.now(timezone.utc).isoformat()
        order_id = uuid.uuid4().hex
        reserve = (
            price * qty * (1 + BOND_COST.commission + BOND_COST.slippage + 0.0001)
            if side == "BUY" else 0.0
        )
        stop = (
            self._finite(stop_price, "止损价格", 0.01)
            if stop_price is not None else None
        )
        risk = None
        conn = self._connection_factory()
        try:
            conn.execute("BEGIN IMMEDIATE")
            account = conn.execute(
                "SELECT available_cash,status FROM fusion_manual_account WHERE account_id=?",
                (account_id,),
            ).fetchone()
            if not account or account[1] != "active":
                raise ValueError("模拟账户不存在或已停用")
            reserve_qty = 0
            if side == "BUY":
                if stop is None:
                    raise ValueError("买入委托必须设置止损价，系统才能计算单笔风险")
                risk = self._buy_risk_assessment(
                    conn, account_id, code, price, stop, qty,
                )
                if qty > risk["max_quantity"]:
                    raise ValueError(
                        f"单笔风险超出账户权益2%上限：按未舍入金额计算超限，预计风险约{risk['risk_amount']:.2f}元，"
                        f"预算{risk['risk_budget']:.2f}元，同券在途和持仓占用后剩余"
                        f"{float(risk['remaining_budget_before_order']):.2f}元，最大建议数量为{risk['max_quantity']}张"
                    )
                if float(account[0]) + 1e-8 < reserve:
                    raise ValueError("可用资金不足")
                conn.execute(
                    """UPDATE fusion_manual_account
                       SET available_cash=available_cash-?,frozen_cash=frozen_cash+?,updated_at=?
                       WHERE account_id=?""",
                    (reserve, reserve, now, account_id),
                )
            elif stop is not None:
                raise ValueError("卖出委托无需填写买入止损价")
            else:
                triggered_stop = conn.execute(
                    """SELECT 1 FROM fusion_manual_stop
                       WHERE account_id=? AND code=? AND status='triggered' LIMIT 1""",
                    (account_id, code),
                ).fetchone()
                if triggered_stop:
                    raise ValueError("该转债保护止损已触发并等待执行，暂不接受新的手动卖出委托")
                pos = conn.execute(
                    "SELECT quantity FROM fusion_manual_position WHERE account_id=? AND code=?",
                    (account_id, code),
                ).fetchone()
                held = int(pos[0]) if pos else 0
                pending = conn.execute(
                    """SELECT COALESCE(SUM(reserved_quantity),0) FROM fusion_manual_order
                       WHERE account_id=? AND code=? AND side='SELL'
                         AND status IN ('pending','partial')""",
                    (account_id, code),
                ).fetchone()[0]
                if qty > held - int(pending or 0):
                    raise ValueError("可卖持仓不足（已扣除其他卖单冻结数量）")
                reserve_qty = qty
            conn.execute(
                """INSERT INTO fusion_manual_order
                   (order_id,account_id,code,side,order_type,limit_price,requested_quantity,
                    filled_quantity,reserved_cash,reserved_quantity,stop_price,risk_amount,risk_pct,
                    status,signal_at,expires_at,reason,created_at,updated_at)
                   VALUES (?,?,?,?, 'LIMIT',?,?,0,?,?,?,?,?, 'pending',?,?,?,?,?)""",
                (
                    order_id, account_id, code, side, price, qty, reserve, reserve_qty, stop,
                    risk["risk_amount"] if risk else None,                    risk["risk_pct"] if risk else None,
                    signal_ts.isoformat(), expiry_ts.isoformat(), str(reason or "")[:240], now, now,
                ),
            )
            self._record_order_event(
                conn, order_id, "created", signal_ts.tz_convert("UTC").isoformat(), "pending",
                qty, 0, str(reason or "")[:240],
                {"limit_price": price, "order_type": "LIMIT", "stop_price": stop,
                 **({"buy_risk": risk} if risk else {})},
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        return {
            "order_id": order_id, "account_id": account_id, "code": code, "side": side,
            "status": "pending", "requested_quantity": qty,
            "reserved_cash": round(reserve, 2), "reserved_quantity": reserve_qty,
            "stop_price": stop,
            "risk_amount": risk["risk_amount"] if risk else None,
            "risk_pct": risk["risk_pct"] if risk else None,
            "risk_budget": risk["risk_budget"] if risk else None,
            **({"buy_risk": risk} if risk else {}),
        }

    def cancel_order(self, order_id: str) -> dict:
        self.ensure_schema()
        conn = self._connection_factory()
        now = datetime.now(timezone.utc).isoformat()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT account_id,reserved_cash,reserved_quantity,status,
                          requested_quantity,filled_quantity,reason
                   FROM fusion_manual_order WHERE order_id=?""",
                (order_id,),
            ).fetchone()
            if not row:
                raise ValueError("模拟委托不存在")
            account_id, reserve, reserve_qty, status, requested, filled, order_reason = row
            if status not in ("pending", "partial"):
                raise ValueError("只有待处理或部分成交委托可以撤销")
            if float(reserve or 0) > 0:
                conn.execute(
                    """UPDATE fusion_manual_account SET available_cash=available_cash+?,
                       frozen_cash=MAX(0,frozen_cash-?),updated_at=? WHERE account_id=?""",
                    (reserve, reserve, now, account_id),
                )
            conn.execute(
                """UPDATE fusion_manual_order SET reserved_cash=0,reserved_quantity=0,
                   status='cancelled',updated_at=? WHERE order_id=?""",
                (now, order_id),
            )
            self._record_order_event(
                conn, order_id, "cancelled", now, "cancelled",
                requested, filled, "用户取消模拟委托",
                {"released_cash": float(reserve or 0), "released_quantity": int(reserve_qty or 0)},
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        return {
            "order_id": order_id, "status": "cancelled",
            "released_cash": round(float(reserve or 0), 2),
            "released_quantity": int(reserve_qty or 0),
        }

    def expire_order(self, order_id: str) -> dict:
        """Atomically expire a pending manual order and release its reservations."""
        self.ensure_schema()
        conn = self._connection_factory()
        now = datetime.now(timezone.utc).isoformat()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT account_id,reserved_cash,reserved_quantity,status,
                          requested_quantity,filled_quantity,reason
                   FROM fusion_manual_order WHERE order_id=?""",
                (order_id,),
            ).fetchone()
            if not row:
                raise ValueError("模拟委托不存在")
            account_id, reserve, reserve_qty, status, requested, filled, order_reason = row
            if status == "expired":
                conn.rollback()
                return {
                    "order_id": order_id, "status": "expired",
                    "released_cash": 0.0, "released_quantity": 0,
                }
            if status not in ("pending", "partial"):
                raise ValueError("只有待处理或部分成交委托可以过期")
            reserve = float(reserve or 0)
            reserve_qty = int(reserve_qty or 0)
            if reserve > 0:
                conn.execute(
                    """UPDATE fusion_manual_account SET available_cash=available_cash+?,
                       frozen_cash=MAX(0,frozen_cash-?),updated_at=? WHERE account_id=?""",
                    (reserve, reserve, now, account_id),
                )
            conn.execute(
                """UPDATE fusion_manual_order SET reserved_cash=0,reserved_quantity=0,
                   status='expired',updated_at=? WHERE order_id=?""",
                (now, order_id),
            )
            self._record_order_event(
                conn, order_id, "expired", now, "expired",
                requested, filled, "委托超过有效期",
                {"released_cash": reserve, "released_quantity": reserve_qty},
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        return {
            "order_id": order_id, "status": "expired",
            "released_cash": round(reserve, 2),
            "released_quantity": reserve_qty,
        }

    def list_fills(self, account_id: str | None = None, limit: int = 200) -> dict:
        self.ensure_schema()
        limit = max(1, min(int(limit), 500))
        sql = """SELECT f.fill_id,f.order_id,o.account_id,o.code,o.side,f.bar_at,
                        f.price,f.quantity,f.fee,f.slippage,f.created_at
                 FROM fusion_manual_fill f
                 JOIN fusion_manual_order o ON o.order_id=f.order_id"""
        args = []
        if account_id:
            sql += " WHERE o.account_id=?"
            args.append(account_id)
        sql += " ORDER BY f.bar_at DESC LIMIT ?"
        args.append(limit)
        conn = self._connection_factory()
        rows = conn.execute(sql, args).fetchall()
        fields = (
            "fill_id", "order_id", "account_id", "code", "side", "bar_at",
            "price", "quantity", "fee", "slippage", "created_at",
        )
        result = [dict(zip(fields, row)) for row in rows]
        stop_sql = """SELECT sf.fill_id,s.parent_order_id,s.account_id,s.code,'SELL',
                             sf.bar_at,sf.price,sf.quantity,sf.fee,sf.slippage,sf.created_at
                      FROM fusion_manual_stop_fill sf
                      JOIN fusion_manual_stop s ON s.stop_id=sf.stop_id"""
        stop_args = []
        if account_id:
            stop_sql += " WHERE s.account_id=?"
            stop_args.append(account_id)
        for row in conn.execute(stop_sql, stop_args).fetchall():
            item = dict(zip(fields, row))
            item["stop_loss"] = True
            result.append(item)
        result.sort(key=lambda item: item["bar_at"], reverse=True)
        return {"fills": result[:limit]}


    def list_pending_manual_orders(self, account_id: str | None = None) -> list[dict]:
        """Return matching candidates; no matching decisions are made here."""
        self.ensure_schema()
        sql = """SELECT order_id,account_id,code,side,limit_price,requested_quantity,
                        filled_quantity,reserved_cash,reserved_quantity,signal_at,expires_at,stop_price
                 FROM fusion_manual_order WHERE status IN ('pending','partial')"""
        args: list[Any] = []
        if account_id:
            sql += " AND account_id=?"
            args.append(account_id)
        sql += " ORDER BY signal_at"
        rows = self._connection_factory().execute(sql, args).fetchall()
        fields = ("order_id","account_id","code","side","limit_price","requested_quantity",
                  "filled_quantity","reserved_cash","reserved_quantity","signal_at","expires_at","stop_price")
        return [dict(zip(fields, row)) for row in rows]

    def get_order_fill_cursor(self, order_id: str) -> str | None:
        row = self._connection_factory().execute(
            "SELECT MAX(bar_at) FROM fusion_manual_fill WHERE order_id=?", (order_id,)
        ).fetchone()
        return row[0] if row else None

    def list_pending_manual_stop_events(
        self, limit: int = 200, account_id: str | None = None,
    ) -> list[dict]:
        self.ensure_schema()
        sql = """SELECT e.event_id,e.stop_id,e.event_type,e.occurred_at,e.payload_json,e.created_at,
                        s.account_id
                 FROM fusion_manual_stop_event e
                 JOIN fusion_manual_stop s ON s.stop_id=e.stop_id
                 WHERE e.acknowledged_at IS NULL"""
        args: list[Any] = []
        if account_id:
            sql += " AND s.account_id=?"
            args.append(account_id)
        sql += " ORDER BY e.created_at,e.event_id LIMIT ?"
        args.append(max(1, min(int(limit), 1000)))
        rows = self._connection_factory().execute(sql, args).fetchall()
        import json
        return [{
            "event_id": row[0], "stop_id": row[1], "event_type": row[2],
            "occurred_at": row[3], "payload": json.loads(row[4]), "created_at": row[5],
            "account_id": row[6],
        } for row in rows]

    def acknowledge_manual_stop_event(
        self, event_id: str, account_id: str | None = None,
    ) -> bool:
        """Acknowledge one durable event, optionally constrained to its owning account."""
        self.ensure_schema()
        conn = self._connection_factory()
        now = datetime.now(timezone.utc).isoformat()
        try:
            cursor = conn.execute(
                """UPDATE fusion_manual_stop_event SET acknowledged_at=?
                   WHERE event_id=? AND acknowledged_at IS NULL
                     AND EXISTS (
                         SELECT 1 FROM fusion_manual_stop s
                         WHERE s.stop_id=fusion_manual_stop_event.stop_id
                           AND (? IS NULL OR s.account_id=?)
                     )""",
                (now, event_id, account_id, account_id),
            )
            conn.commit()
            return cursor.rowcount == 1
        except Exception:
            conn.rollback()
            raise

    def get_manual_stop_snapshot(self, stop_id: str) -> dict | None:
        row = self._connection_factory().execute(
            """SELECT stop_id,parent_order_id,account_id,code,stop_price,requested_quantity,
                      filled_quantity,status,last_checked_at,triggered_at
               FROM fusion_manual_stop WHERE stop_id=?""", (stop_id,)
        ).fetchone()
        if not row:
            return None
        fields = ("stop_id","parent_order_id","account_id","code","stop_price",
                  "requested_quantity","filled_quantity","status","last_checked_at","triggered_at")
        return dict(zip(fields, row))

    def list_active_manual_stops(self) -> list[dict]:
        self.ensure_schema()
        rows = self._connection_factory().execute(
            """SELECT stop_id,parent_order_id,account_id,code,stop_price,requested_quantity,
                      filled_quantity,status,last_checked_at
               FROM fusion_manual_stop WHERE status IN ('active','triggered') ORDER BY created_at"""
        ).fetchall()
        fields = ("stop_id","parent_order_id","account_id","code","stop_price","requested_quantity",
                  "filled_quantity","status","last_checked_at")
        return [dict(zip(fields, row)) for row in rows]

    def advance_manual_stop_cursor(self, stop_id: str, bar_at: str) -> bool:
        """Advance a stop cursor monotonically under a write lock."""
        conn = self._connection_factory()
        now = datetime.now(timezone.utc).isoformat()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT status,last_checked_at FROM fusion_manual_stop WHERE stop_id=?", (stop_id,)
            ).fetchone()
            if not row or row[0] not in ("active","triggered"):
                conn.rollback()
                return False
            if row[1] and str(row[1]) >= str(bar_at):
                conn.rollback()
                return False
            conn.execute(
                "UPDATE fusion_manual_stop SET last_checked_at=?,updated_at=? WHERE stop_id=?",
                (bar_at,now,stop_id),
            )
            conn.commit()
            return True
        except Exception:
            conn.rollback()
            raise

    def trigger_manual_stop(self, stop_id: str, bar_at: str) -> dict:
        """Atomically trigger protection, cancel conflicting sells and remaining parent buy."""
        self.ensure_schema()
        conn = self._connection_factory()
        now = datetime.now(timezone.utc).isoformat()
        try:
            conn.execute("BEGIN IMMEDIATE")
            stop = conn.execute(
                """SELECT parent_order_id,account_id,code,status,last_checked_at
                   FROM fusion_manual_stop WHERE stop_id=?""", (stop_id,)
            ).fetchone()
            if not stop or stop[3] not in ("active","triggered"):
                conn.rollback()
                return {"triggered": False, "reason": "inactive"}
            parent_id,aid,code,status,last_checked = stop
            if last_checked and str(last_checked) >= str(bar_at):
                conn.rollback()
                return {"triggered": False, "reason": "already_checked"}
            newly = status != "triggered"
            if newly:
                pending = conn.execute(
                    """SELECT order_id,reserved_quantity FROM fusion_manual_order
                       WHERE account_id=? AND code=? AND side='SELL'
                         AND status IN ('pending','partial')""", (aid,code)
                ).fetchall()
                for order_id,reserved_qty in pending:
                    conn.execute(
                        """UPDATE fusion_manual_order SET status='cancelled',reserved_quantity=0,
                           updated_at=? WHERE order_id=?""", (now,order_id)
                    )
                parent = conn.execute(
                    "SELECT side,status,reserved_cash FROM fusion_manual_order WHERE order_id=?",
                    (parent_id,),
                ).fetchone()
                if parent and parent[0] == "BUY" and parent[1] in ("pending","partial"):
                    release = max(0.0,float(parent[2] or 0))
                    if release:
                        conn.execute(
                            """UPDATE fusion_manual_account SET available_cash=available_cash+?,
                               frozen_cash=MAX(0,frozen_cash-?),updated_at=? WHERE account_id=?""",
                            (release,release,now,aid),                        )
                    conn.execute(
                        """UPDATE fusion_manual_order SET status='cancelled',reserved_cash=0,
                           updated_at=? WHERE order_id=?""", (now,parent_id)
                    )
                # Do not advance last_checked_at here: a crash before the fill must
                # leave this trigger Bar replayable. The fill transaction advances it
                # together with the position, cash and stop-fill writes.
                conn.execute(
                    """UPDATE fusion_manual_stop SET status='triggered',triggered_at=?,
                       updated_at=? WHERE stop_id=?""",
                    (bar_at,now,stop_id),
                )
            # Preserve the legacy behavior: once triggered, an empty position
            # cancels protection instead of leaving a permanently pending stop.
            position = conn.execute(
                "SELECT quantity FROM fusion_manual_position WHERE account_id=? AND code=?",
                (aid,code),
            ).fetchone()
            if not position or int(position[0]) <= 0:
                conn.execute(
                    """UPDATE fusion_manual_stop SET status='cancelled',last_checked_at=?,
                       updated_at=? WHERE stop_id=?""", (bar_at,now,stop_id)
                )
                conn.commit()
                return {"triggered": False, "reason": "position_empty", "stop_id": stop_id}
            if newly:
                event_id = uuid.uuid5(uuid.NAMESPACE_URL, f"manual-stop-trigger:{stop_id}:{bar_at}").hex
                conn.execute(
                    """INSERT OR IGNORE INTO fusion_manual_stop_event
                       (event_id,stop_id,event_type,occurred_at,payload_json,created_at)
                       VALUES (?,?, 'triggered',?,?,?)""",
                    (event_id, stop_id, bar_at,
                     __import__("json").dumps({
                         "stop_id": stop_id, "account_id": aid, "code": code,
                         "parent_order_id": parent_id, "triggered_at": bar_at,
                     }, ensure_ascii=False, sort_keys=True), now),
                )
            # Existing triggered stops deliberately keep their prior cursor until
            # a fill (or an explicit no-fill decision) commits the current Bar.
            conn.commit()
            return {"triggered": newly, "stop_id": stop_id, "account_id": aid, "code": code,
                    "parent_order_id": parent_id, "triggered_at": bar_at}
        except Exception:
            conn.rollback()
            raise

    def apply_manual_order_fill(self, *, order_id: str, bar_at: str,
                                fill_calculator: Any) -> dict:
        """Run an Application-owned pure fill calculator against locked ledger state."""
        self.ensure_schema()
        conn = self._connection_factory()
        now = datetime.now(timezone.utc).isoformat()
        fill_id = uuid.uuid4().hex
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT account_id,code,side,requested_quantity,filled_quantity,
                          reserved_cash,reserved_quantity,status,stop_price
                   FROM fusion_manual_order WHERE order_id=?""", (order_id,)
            ).fetchone()
            if not row:
                conn.rollback()
                return {"filled": False, "reason": "order_not_found"}
            fields = ("account_id","code","side","requested_quantity","filled_quantity",
                      "reserved_cash","reserved_quantity","status","stop_price")
            order = dict(zip(fields, row))
            duplicate = conn.execute(
                """SELECT fill_id,price,quantity,fee,slippage,result_json
                   FROM fusion_manual_fill WHERE order_id=? AND bar_at=?""",
                (order_id,bar_at),
            ).fetchone()
            if duplicate:
                if duplicate[5]:
                    replay = json.loads(duplicate[5])
                    replay["idempotent_replay"] = True
                    conn.rollback()
                    return replay
                legacy = {
                    "filled": True, "fill_id": duplicate[0], "order_id": order_id,
                    "account_id": order["account_id"], "code": order["code"],
                    "side": order["side"], "bar_at": bar_at,
                    "price": float(duplicate[1]), "quantity": int(duplicate[2]),
                    "fee": float(duplicate[3]), "slippage": float(duplicate[4]),
                    "status": order["status"], "idempotent_replay": True,
                    "legacy_result_reconstructed": True,
                }
                conn.rollback()
                return legacy
            if order["status"] not in ("pending","partial"):
                conn.rollback()
                return {"filled": False, "reason": "order_not_pending"}
            latest_bar = conn.execute(
                "SELECT MAX(bar_at) FROM fusion_manual_fill WHERE order_id=?", (order_id,)
            ).fetchone()[0]
            if latest_bar and str(bar_at) <= str(latest_bar):
                conn.rollback()
                return {"filled": False, "reason": "stale_bar"}
            position_row = conn.execute(
                """SELECT position_id,quantity,average_cost,entry_fee,last_price,realized_pnl
                   FROM fusion_manual_position WHERE account_id=? AND code=?""",
                (order["account_id"],order["code"]),
            ).fetchone()
            position_fields = ("position_id","quantity","average_cost","entry_fee","last_price","realized_pnl")
            position = dict(zip(position_fields, position_row)) if position_row else None

            # The callback is supplied by Application and performs all quantity,
            # fee, slippage, average-cost and PnL calculations from this locked snapshot.
            plan = fill_calculator(order, position)
            if not plan or not plan.get("filled"):
                conn.rollback()
                return plan or {"filled": False, "reason": "fill_rejected"}
            qty = int(plan["quantity"])
            price = float(plan["price"])
            fee = float(plan["fee"])
            slippage = float(plan["slippage"])
            if not all(math.isfinite(value) for value in (price, fee, slippage)):
                raise ValueError("Application fill plan contains non-finite price or cost")
            for key in ("average_cost", "entry_fee", "realized_pnl", "cash_proceeds"):
                if key in plan and not math.isfinite(float(plan[key])):
                    raise ValueError(f"Application fill plan contains non-finite {key}")
            if qty < 10 or qty % 10:
                raise ValueError("Application fill plan quantity must be a positive 10-lot multiple")
            max_quantity = max(
                0, int(order["requested_quantity"]) - int(order["filled_quantity"])
            )
            if order["side"] == "SELL":
                max_quantity = min(max_quantity, int(order["reserved_quantity"] or 0))
                if not position or int(position["quantity"]) < qty:
                    raise ValueError("Application fill plan exceeds current sellable position")
            if qty > max_quantity or price <= 0 or fee < 0 or slippage < 0:
                raise ValueError("Application fill plan violates locked order constraints")

            current_position_quantity = int(position["quantity"]) if position else 0
            expected_position_quantity = (
                current_position_quantity + qty if order["side"] == "BUY"
                else current_position_quantity - qty if position else -1
            )
            if int(plan["position_quantity"]) != expected_position_quantity:
                raise ValueError("Application fill plan position quantity does not reconcile")
            if float(plan["entry_fee"]) < -0.000001:
                raise ValueError("Application fill plan entry fee cannot be negative")

            if order["side"] == "BUY":
                if float(plan["average_cost"]) <= 0:
                    raise ValueError("Application BUY fill plan average cost must be positive")
                reserve_part = float(plan["reserve_part"])
                cash_cost = float(plan["cash_cost"])
                if cash_cost < 0:
                    raise ValueError("Application fill plan cash cost cannot be negative")
                if not all(math.isfinite(value) for value in (reserve_part, cash_cost)):
                    raise ValueError("Application fill plan contains non-finite reservation values")
                if reserve_part < 0 or reserve_part > float(order["reserved_cash"] or 0) + 0.02:
                    raise ValueError("Application fill plan exceeds locked cash reservation")
                if cash_cost > reserve_part + 0.02:
                    raise ValueError("Application fill plan cash cost exceeds reservation")
                conn.execute(
                    """UPDATE fusion_manual_account SET frozen_cash=MAX(0,frozen_cash-?),
                       available_cash=available_cash+?-?,updated_at=? WHERE account_id=?""",
                    (reserve_part,reserve_part,cash_cost,now,order["account_id"]),
                )
                if position:
                    conn.execute(
                        """UPDATE fusion_manual_position SET quantity=?,average_cost=?,
                           entry_fee=?,last_price=?,updated_at=? WHERE position_id=?""",
                        (int(plan["position_quantity"]),float(plan["average_cost"]),
                         float(plan["entry_fee"]),price,now,position["position_id"]),
                    )
                else:
                    conn.execute(
                        """INSERT INTO fusion_manual_position
                           (position_id,account_id,code,quantity,average_cost,entry_fee,last_price,
                            realized_pnl,opened_at,updated_at) VALUES (?,?,?,?,?,?,?,0,?,?)""",
                        (uuid.uuid4().hex,order["account_id"],order["code"],qty,price,fee,price,bar_at,now),
                    )
                stop_price = conn.execute(
                    "SELECT stop_price FROM fusion_manual_order WHERE order_id=?", (order_id,)
                ).fetchone()
                if stop_price and stop_price[0] is not None:
                    stop = conn.execute(
                        "SELECT stop_id FROM fusion_manual_stop WHERE parent_order_id=?", (order_id,)
                    ).fetchone()
                    if stop:
                        # A manual sale may have consumed all protected units while
                        # the parent buy was still partial. Protect the new fill only.
                        updated = conn.execute(
                            """UPDATE fusion_manual_stop SET requested_quantity=requested_quantity+?,
                               status='active',last_checked_at=?,updated_at=? WHERE stop_id=?
                               AND (status='active' OR (status='cancelled' AND requested_quantity=0
                                 AND filled_quantity=0 AND triggered_at IS NULL))""",
                            (qty,bar_at,now,stop[0]),
                        )
                        if updated.rowcount != 1:
                            raise ValueError("保护止损状态异常，拒绝追加成交")
                    else:
                        conn.execute(
                            """INSERT INTO fusion_manual_stop
                               (stop_id,parent_order_id,account_id,code,stop_price,requested_quantity,                                filled_quantity,status,last_checked_at,created_at,updated_at)
                               VALUES (?,?,?,?,?,?,0,'active',?,?,?)""",
                            (uuid.uuid4().hex,order_id,order["account_id"],order["code"],
                             float(stop_price[0]),qty,bar_at,now,now),
                        )
                # 买入成交：扣除本次成交占用的冻结资金，并保留订单的冻结数量口径。
                reserve_left = max(0.0, float(order["reserved_cash"] or 0) - reserve_part)
                reserve_qty_left = int(order["reserved_quantity"] or 0)
            else:
                # 卖出成交：从成交计划取得实际回款，随后更新持仓与可用资金。
                cash_proceeds = float(plan["cash_proceeds"])
                if not math.isfinite(cash_proceeds) or cash_proceeds < 0:
                    raise ValueError("Application SELL fill plan cash proceeds must be finite and non-negative")
                conn.execute(
                    """UPDATE fusion_manual_position SET quantity=?,entry_fee=?,last_price=?,
                       realized_pnl=realized_pnl+?,updated_at=? WHERE position_id=?""",
                    (int(plan["position_quantity"]),float(plan["entry_fee"]),price,
                     float(plan["realized_pnl"]),now,position["position_id"]),
                )
                conn.execute(
                    """UPDATE fusion_manual_account SET available_cash=available_cash+?,
                       realized_pnl=realized_pnl+?,updated_at=? WHERE account_id=?""",
                    (float(plan["cash_proceeds"]),float(plan["realized_pnl"]),now,order["account_id"]),
                )
                self._stop_protection_repository.reduce_active_stops_fifo(
                    conn,order["account_id"],order["code"],qty,now
                )
                reserve_left = float(order["reserved_cash"] or 0)
                reserve_qty_left = max(0,int(order["reserved_quantity"] or 0)-qty)

            conn.execute(
                """INSERT INTO fusion_manual_fill
                   (fill_id,order_id,bar_at,price,quantity,fee,slippage,created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (fill_id,order_id,bar_at,price,qty,fee,slippage,now),
            )
            new_filled = int(order["filled_quantity"])+qty
            status = "filled" if new_filled >= int(order["requested_quantity"]) else "partial"
            conn.execute(
                """UPDATE fusion_manual_order SET filled_quantity=?,reserved_cash=?,
                   reserved_quantity=?,status=?,updated_at=? WHERE order_id=?""",
                (new_filled,reserve_left,reserve_qty_left,status,now,order_id),
            )
            self._record_order_event(
                conn, order_id, "fill", self._utc_event_timestamp(bar_at), status,
                int(order["requested_quantity"]), new_filled, "",
                {"fill_id": fill_id, "price": price, "quantity": qty,
                 "fee": fee, "slippage": slippage},
            )
            result = {
                "filled": True, "fill_id": fill_id, "order_id": order_id,
                "account_id": order["account_id"], "code": order["code"],
                "side": order["side"], "bar_at": bar_at, "price": price,
                "quantity": qty, "fee": fee, "slippage": slippage,
                "status": status,
            }
            conn.execute(
                "UPDATE fusion_manual_fill SET result_json=? WHERE fill_id=?",
                (json.dumps(result, ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"), allow_nan=False), fill_id),
            )
            conn.commit()
            return result
        except Exception:
            conn.rollback()
            raise
    def apply_manual_stop_fill(self, *, stop_id: str, bar_at: str,
                               fill_calculator: Any) -> dict:
        """Apply an Application-owned stop fill plan atomically with its Bar cursor."""
        self.ensure_schema()
        conn = self._connection_factory()
        now = datetime.now(timezone.utc).isoformat()
        fill_id = uuid.uuid4().hex
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT parent_order_id,account_id,code,stop_price,requested_quantity,
                          filled_quantity,status,last_checked_at
                   FROM fusion_manual_stop WHERE stop_id=?""", (stop_id,)
            ).fetchone()
            if not row:
                conn.rollback()
                return {"filled": False,"reason": "stop_not_found"}
            fields = ("parent_order_id","account_id","code","stop_price","requested_quantity",
                      "filled_quantity","status","last_checked_at")
            stop = dict(zip(fields, row))
            duplicate = conn.execute(
                """SELECT fill_id,price,quantity,fee,slippage,result_json
                   FROM fusion_manual_stop_fill WHERE stop_id=? AND bar_at=?""",
                (stop_id,bar_at),
            ).fetchone()
            if duplicate:
                if duplicate[5]:
                    replay = json.loads(duplicate[5])
                    replay["idempotent_replay"] = True
                    conn.rollback()
                    return replay
                legacy = {
                    "filled": True, "fill_id": duplicate[0], "stop_id": stop_id,
                    "parent_order_id": stop["parent_order_id"],
                    "account_id": stop["account_id"], "code": stop["code"],
                    "bar_at": bar_at, "price": float(duplicate[1]),
                    "quantity": int(duplicate[2]), "fee": float(duplicate[3]),
                    "slippage": float(duplicate[4]), "status": stop["status"],
                    "stop_loss": True, "idempotent_replay": True,
                    "legacy_result_reconstructed": True,
                }
                conn.rollback()
                return legacy
            if stop["status"] != "triggered":
                conn.rollback()
                return {"filled": False,"reason": "stop_not_triggered"}
            if stop["last_checked_at"] and str(bar_at) <= str(stop["last_checked_at"]):
                conn.rollback()
                return {"filled": False,"reason": "stale_bar"}
            position_row = conn.execute(
                """SELECT position_id,quantity,average_cost,entry_fee,last_price,realized_pnl
                   FROM fusion_manual_position WHERE account_id=? AND code=?""",
                (stop["account_id"],stop["code"]),
            ).fetchone()
            if not position_row or int(position_row[1]) <= 0:
                conn.execute(
                    """UPDATE fusion_manual_stop SET status='cancelled',last_checked_at=?,
                       updated_at=? WHERE stop_id=?""", (bar_at,now,stop_id)
                )
                conn.commit()
                return {"filled": False,"reason": "position_empty"}
            position_fields = ("position_id","quantity","average_cost","entry_fee","last_price","realized_pnl")
            position = dict(zip(position_fields, position_row))

            # Quantity, stop execution price, fee, allocated entry cost and PnL
            # are computed by Application from this lock-protected current snapshot.
            plan = fill_calculator(stop, position)
            if not plan or not plan.get("filled"):
                if plan and plan.get("reason") == "below_lot":
                    conn.execute(
                        "UPDATE fusion_manual_stop SET last_checked_at=?,updated_at=? WHERE stop_id=?",
                        (bar_at,now,stop_id),
                    )
                    conn.commit()
                    return plan
                conn.rollback()
                return plan or {"filled": False,"reason": "fill_rejected"}

            qty = int(plan["quantity"])
            price = float(plan["price"])
            fee = float(plan["fee"])
            slippage = float(plan["slippage"])
            if not all(math.isfinite(value) for value in (
                price, fee, slippage, float(plan["cash_proceeds"]),
                float(plan["entry_fee"]), float(plan["realized_pnl"]),
            )):
                raise ValueError("Application stop fill plan contains non-finite values")
            if qty < 10 or qty % 10:
                raise ValueError("Application stop fill quantity must be a positive 10-lot multiple")
            max_quantity = min(
                max(0, int(stop["requested_quantity"]) - int(stop["filled_quantity"])),
                int(position["quantity"]),
            )
            if qty > max_quantity or price <= 0 or fee < 0 or slippage < 0:
                raise ValueError("Application stop fill plan violates locked position constraints")
            if int(plan["position_quantity"]) != int(position["quantity"]) - qty:
                raise ValueError("Application stop fill plan position quantity does not reconcile")
            if float(plan["entry_fee"]) < -0.000001 or float(plan["cash_proceeds"]) < 0:
                raise ValueError("Application stop fill plan has invalid entry fee or proceeds")
            conn.execute(
                """UPDATE fusion_manual_position SET quantity=?,entry_fee=?,last_price=?,
                   realized_pnl=realized_pnl+?,updated_at=? WHERE position_id=?""",
                (int(plan["position_quantity"]),float(plan["entry_fee"]),price,
                 float(plan["realized_pnl"]),now,position["position_id"]),
            )
            # Keep every remaining active protection quantity aligned with the
            # post-fill position, in the same transaction as this stop fill.
            self._stop_protection_repository.reduce_active_stops_fifo(
                conn, stop["account_id"], stop["code"], qty, now,
                exclude_stop_id=stop_id,
            )
            conn.execute(
                """UPDATE fusion_manual_account SET available_cash=available_cash+?,
                   realized_pnl=realized_pnl+?,updated_at=? WHERE account_id=?""",
                (float(plan["cash_proceeds"]),float(plan["realized_pnl"]),now,stop["account_id"]),
            )
            conn.execute(
                """INSERT INTO fusion_manual_stop_fill
                   (fill_id,stop_id,bar_at,price,quantity,fee,slippage,created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (fill_id,stop_id,bar_at,price,qty,fee,slippage,now),
            )
            new_filled = int(stop["filled_quantity"])+qty
            status = "filled" if new_filled >= int(stop["requested_quantity"]) else "triggered"
            conn.execute(
                """UPDATE fusion_manual_stop SET filled_quantity=?,status=?,last_checked_at=?,
                   updated_at=? WHERE stop_id=?""",
                (new_filled,status,bar_at,now,stop_id),
            )
            conn.execute(
                """INSERT OR IGNORE INTO fusion_manual_stop_event
                   (event_id,stop_id,event_type,occurred_at,payload_json,created_at)
                   VALUES (?,?,?,?,?,?)""",
                (uuid.uuid4().hex, stop_id, "fill", self._utc_event_timestamp(bar_at),
                 json.dumps({"fill_id": fill_id, "quantity": qty, "price": price,
                             "fee": fee, "status": status},
                            ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                 now),
            )
            result = {
                "filled": True, "fill_id": fill_id, "stop_id": stop_id,
                "parent_order_id": stop["parent_order_id"],
                "account_id": stop["account_id"], "code": stop["code"],
                "bar_at": bar_at, "price": price, "quantity": qty,
                "fee": fee, "slippage": slippage, "status": status,
                "stop_loss": True,
            }
            conn.execute(
                "UPDATE fusion_manual_stop_fill SET result_json=? WHERE fill_id=?",
                (json.dumps(result, ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"), allow_nan=False), fill_id),
            )
            conn.commit()
            return result
        except Exception:
            conn.rollback()
            raise


__all__ = ["ManualPaperLedgerRepository"]