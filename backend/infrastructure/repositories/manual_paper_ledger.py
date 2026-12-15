# -*- coding: utf-8 -*-
"""Infrastructure persistence adapter for independent manual-paper accounts."""
from __future__ import annotations

import uuid
import pandas as pd
from datetime import datetime, timezone
from typing import Any

from stock_analysis import store
from stock_analysis.config import BOND_COST
from infrastructure.repositories.fusion_paper_ledger import FusionPaperLedgerRepository
from infrastructure.repositories.manual_paper_stop_protection import ManualPaperStopProtectionRepository


class ManualPaperLedgerRepository:
    """V1 manual account SQL and atomic cash/position reservation operations."""

    @staticmethod
    def ensure_schema() -> None:
        FusionPaperLedgerRepository.ensure_schema()

    @staticmethod
    def _finite(value: Any, label: str, minimum: float = 0.0) -> float:
        return FusionPaperLedgerRepository._finite(value, label, minimum)

    @staticmethod
    def list_orders(account_id: str | None = None, limit: int = 200) -> dict:
        ManualPaperLedgerRepository.ensure_schema()
        limit = max(1, min(int(limit), 500))
        sql = """SELECT order_id,account_id,code,side,order_type,limit_price,
                        requested_quantity,filled_quantity,reserved_cash,reserved_quantity,
                        stop_price,risk_amount,risk_pct,status,signal_at,expires_at,reason,created_at,updated_at
                 FROM fusion_manual_order"""
        args = []
        if account_id:
            sql += " WHERE account_id=?"
            args.append(account_id)
        conn = store.connect()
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

    @staticmethod
    def _buy_risk_assessment(conn, account_id: str, limit_price: float,
                             stop_price: float, quantity: int) -> dict:
        if stop_price <= 0 or stop_price >= limit_price:
            raise ValueError("买入止损价必须大于0且低于委托限价")
        account = conn.execute(
            "SELECT available_cash,frozen_cash FROM fusion_manual_account WHERE account_id=?",
            (account_id,),
        ).fetchone()
        if not account:
            raise ValueError("模拟账户不存在")
        positions = conn.execute(
            "SELECT quantity,last_price FROM fusion_manual_position WHERE account_id=? AND quantity>0",
            (account_id,),
        ).fetchall()
        market_value = sum(int(row[0]) * float(row[1]) for row in positions)
        equity = max(0.0, float(account[0]) + float(account[1]) + market_value)
        budget = equity * 0.02
        cost_buffer = limit_price * (
            2 * BOND_COST.commission + 2 * BOND_COST.slippage + 0.0001
        )
        risk_per_bond = (limit_price - stop_price) + cost_buffer
        max_quantity = int(budget / risk_per_bond / 10) * 10 if risk_per_bond > 0 else 0
        risk_amount = risk_per_bond * quantity
        risk_pct = risk_amount / equity if equity > 0 else 1.0
        return {
            "equity": round(equity, 2), "risk_budget": round(budget, 2),
            "risk_per_bond": round(risk_per_bond, 6),
            "risk_amount": round(risk_amount, 2), "risk_pct": round(risk_pct, 8),
            "max_quantity": max_quantity,
        }

    @staticmethod
    def create_order(account_id: str, code: str, side: str, limit_price: float,
                     quantity: int, signal_at: str, expires_at: str, reason: str = "",
                     stop_price: float | None = None) -> dict:
        ManualPaperLedgerRepository.ensure_schema()
        code, side = str(code).strip(), str(side).upper().strip()
        if not code.isdigit() or len(code) != 6:
            raise ValueError("转债代码必须是6位数字")
        if side not in ("BUY", "SELL"):
            raise ValueError("委托方向仅支持BUY/SELL")
        price = ManualPaperLedgerRepository._finite(limit_price, "委托价格", 0.01)
        qty = int(quantity)
        if qty < 10 or qty % 10:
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
            ManualPaperLedgerRepository._finite(stop_price, "止损价格", 0.01)
            if stop_price is not None else None
        )
        risk = None
        conn = store.connect()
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
                risk = ManualPaperLedgerRepository._buy_risk_assessment(
                    conn, account_id, price, stop, qty,
                )
                if risk["risk_amount"] > risk["risk_budget"] + 1e-8:
                    raise ValueError(
                        f"单笔风险超出账户权益2%上限：预计风险{risk['risk_amount']:.2f}元，"
                        f"预算{risk['risk_budget']:.2f}元；当前止损价下最大建议数量为{risk['max_quantity']}张"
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
                    risk["risk_amount"] if risk else None,
                    risk["risk_pct"] if risk else None,
                    signal_ts.isoformat(), expiry_ts.isoformat(), str(reason or "")[:240], now, now,
                ),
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
        }

    @staticmethod
    def cancel_order(order_id: str) -> dict:
        ManualPaperLedgerRepository.ensure_schema()
        conn = store.connect()
        now = datetime.now(timezone.utc).isoformat()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT account_id,reserved_cash,reserved_quantity,status
                   FROM fusion_manual_order WHERE order_id=?""",
                (order_id,),
            ).fetchone()
            if not row:
                raise ValueError("模拟委托不存在")
            account_id, reserve, reserve_qty, status = row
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
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        return {
            "order_id": order_id, "status": "cancelled",
            "released_cash": round(float(reserve or 0), 2),
            "released_quantity": int(reserve_qty or 0),
        }

    @staticmethod
    def expire_order(order_id: str) -> dict:
        """Atomically expire a pending manual order and release its reservations."""
        ManualPaperLedgerRepository.ensure_schema()
        conn = store.connect()
        now = datetime.now(timezone.utc).isoformat()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT account_id,reserved_cash,reserved_quantity,status
                   FROM fusion_manual_order WHERE order_id=?""",
                (order_id,),
            ).fetchone()
            if not row:
                raise ValueError("模拟委托不存在")
            account_id, reserve, reserve_qty, status = row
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
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        return {
            "order_id": order_id, "status": "expired",
            "released_cash": round(reserve, 2),
            "released_quantity": reserve_qty,
        }

    @staticmethod
    def list_fills(account_id: str | None = None, limit: int = 200) -> dict:
        ManualPaperLedgerRepository.ensure_schema()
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
        conn = store.connect()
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


    @staticmethod
    def list_pending_manual_orders(account_id: str | None = None) -> list[dict]:
        """Return matching candidates; no matching decisions are made here."""
        ManualPaperLedgerRepository.ensure_schema()
        sql = """SELECT order_id,account_id,code,side,limit_price,requested_quantity,
                        filled_quantity,reserved_cash,reserved_quantity,signal_at,expires_at,stop_price
                 FROM fusion_manual_order WHERE status IN ('pending','partial')"""
        args: list[Any] = []
        if account_id:
            sql += " AND account_id=?"
            args.append(account_id)
        sql += " ORDER BY signal_at"
        rows = store.connect().execute(sql, args).fetchall()
        fields = ("order_id","account_id","code","side","limit_price","requested_quantity",
                  "filled_quantity","reserved_cash","reserved_quantity","signal_at","expires_at","stop_price")
        return [dict(zip(fields, row)) for row in rows]

    @staticmethod
    def get_order_fill_cursor(order_id: str) -> str | None:
        row = store.connect().execute(
            "SELECT MAX(bar_at) FROM fusion_manual_fill WHERE order_id=?", (order_id,)
        ).fetchone()
        return row[0] if row else None

    @staticmethod
    def list_active_manual_stops() -> list[dict]:
        ManualPaperLedgerRepository.ensure_schema()
        rows = store.connect().execute(
            """SELECT stop_id,parent_order_id,account_id,code,stop_price,requested_quantity,
                      filled_quantity,status,last_checked_at
               FROM fusion_manual_stop WHERE status IN ('active','triggered') ORDER BY created_at"""
        ).fetchall()
        fields = ("stop_id","parent_order_id","account_id","code","stop_price","requested_quantity",
                  "filled_quantity","status","last_checked_at")
        return [dict(zip(fields, row)) for row in rows]

    @staticmethod
    def advance_manual_stop_cursor(stop_id: str, bar_at: str) -> bool:
        """Advance a stop cursor monotonically under a write lock."""
        conn = store.connect()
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

    @staticmethod
    def trigger_manual_stop(stop_id: str, bar_at: str) -> dict:
        """Atomically trigger protection, cancel conflicting sells and remaining parent buy."""
        conn = store.connect()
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
                            (release,release,now,aid),
                        )
                    conn.execute(
                        """UPDATE fusion_manual_order SET status='cancelled',reserved_cash=0,
                           updated_at=? WHERE order_id=?""", (now,parent_id)
                    )
                conn.execute(
                    """UPDATE fusion_manual_stop SET status='triggered',triggered_at=?,
                       last_checked_at=?,updated_at=? WHERE stop_id=?""",
                    (bar_at,bar_at,now,stop_id),
                )
            else:
                conn.execute(
                    "UPDATE fusion_manual_stop SET last_checked_at=?,updated_at=? WHERE stop_id=?",
                    (bar_at,now,stop_id),
                )
            conn.commit()
            return {"triggered": newly, "stop_id": stop_id, "account_id": aid, "code": code,
                    "parent_order_id": parent_id, "triggered_at": bar_at}
        except Exception:
            conn.rollback()
            raise

    @staticmethod
    def apply_manual_order_fill(*, order_id: str, bar_at: str, price: float,
                                quantity: int, fee: float, slippage: float) -> dict:
        """Persist one precomputed fill atomically; all mutable state is re-read under lock."""
        conn = store.connect()
        now = datetime.now(timezone.utc).isoformat()
        fill_id = uuid.uuid4().hex
        try:
            conn.execute("BEGIN IMMEDIATE")
            order = conn.execute(
                """SELECT account_id,code,side,requested_quantity,filled_quantity,
                          reserved_cash,reserved_quantity,status
                   FROM fusion_manual_order WHERE order_id=?""", (order_id,)
            ).fetchone()
            if not order or order[7] not in ("pending","partial"):
                conn.rollback()
                return {"filled": False, "reason": "order_not_pending"}
            aid,code,side,requested,filled,reserved_cash,reserved_qty,_ = order
            duplicate = conn.execute(
                "SELECT 1 FROM fusion_manual_fill WHERE order_id=? AND bar_at=?",
                (order_id,bar_at),
            ).fetchone()
            if duplicate:
                conn.rollback()
                return {"filled": False, "reason": "duplicate_bar"}
            remaining = max(0,int(requested)-int(filled))
            qty = min(int(quantity),remaining)//10*10
            if qty < 10:
                conn.rollback()
                return {"filled": False, "reason": "no_remaining_quantity"}
            if side == "BUY":
                reserve_part = float(reserved_cash or 0) * qty / max(remaining,1)
                actual = float(price)*qty + float(fee)
                if actual > reserve_part + 0.02:
                    conn.rollback()
                    return {"filled": False, "reason": "reserved_cash_insufficient"}
                conn.execute(
                    """UPDATE fusion_manual_account SET frozen_cash=MAX(0,frozen_cash-?),
                       available_cash=available_cash+?-?,updated_at=? WHERE account_id=?""",
                    (reserve_part,reserve_part,actual,now,aid),
                )
                pos = conn.execute(
                    """SELECT position_id,quantity,average_cost,entry_fee FROM fusion_manual_position
                       WHERE account_id=? AND code=?""", (aid,code)
                ).fetchone()
                if pos:
                    pid,pqty,avg,old_fee = pos
                    new_qty = int(pqty)+qty
                    new_avg = (float(avg)*int(pqty)+float(price)*qty)/new_qty
                    conn.execute(
                        """UPDATE fusion_manual_position SET quantity=?,average_cost=?,
                           entry_fee=entry_fee+?,last_price=?,updated_at=? WHERE position_id=?""",
                        (new_qty,new_avg,fee,price,now,pid),
                    )
                else:
                    pid = uuid.uuid4().hex
                    conn.execute(
                        """INSERT INTO fusion_manual_position
                           (position_id,account_id,code,quantity,average_cost,entry_fee,last_price,
                            realized_pnl,opened_at,updated_at) VALUES (?,?,?,?,?,?,?,0,?,?)""",
                        (pid,aid,code,qty,price,fee,price,bar_at,now),
                    )
                stop_price = conn.execute(
                    "SELECT stop_price FROM fusion_manual_order WHERE order_id=?", (order_id,)
                ).fetchone()
                if stop_price and stop_price[0] is not None:
                    stop = conn.execute(
                        "SELECT stop_id FROM fusion_manual_stop WHERE parent_order_id=?", (order_id,)
                    ).fetchone()
                    if stop:
                        conn.execute(
                            """UPDATE fusion_manual_stop SET requested_quantity=requested_quantity+?,
                               last_checked_at=?,updated_at=? WHERE stop_id=?""",
                            (qty,bar_at,now,stop[0]),
                        )
                    else:
                        conn.execute(
                            """INSERT INTO fusion_manual_stop
                               (stop_id,parent_order_id,account_id,code,stop_price,requested_quantity,
                                filled_quantity,status,last_checked_at,created_at,updated_at)
                               VALUES (?,?,?,?,?,?,0,'active',?,?,?)""",
                            (uuid.uuid4().hex,order_id,aid,code,float(stop_price[0]),qty,bar_at,now,now),
                        )
                reserve_left = max(0.0,float(reserved_cash or 0)-reserve_part)
                reserve_qty_left = int(reserved_qty or 0)
            else:
                pos = conn.execute(
                    """SELECT position_id,quantity,average_cost,entry_fee FROM fusion_manual_position
                       WHERE account_id=? AND code=?""", (aid,code)
                ).fetchone()
                if not pos or int(pos[1]) < qty:
                    conn.rollback()
                    return {"filled": False, "reason": "position_insufficient"}
                pid,pqty,avg,entry_fee = pos
                allocated = float(entry_fee)*qty/int(pqty)
                pnl = float(price)*qty-float(fee)-float(avg)*qty-allocated
                conn.execute(
                    """UPDATE fusion_manual_position SET quantity=quantity-?,entry_fee=entry_fee-?,
                       last_price=?,realized_pnl=realized_pnl+?,updated_at=? WHERE position_id=?""",
                    (qty,allocated,price,pnl,now,pid),
                )
                conn.execute(
                    """UPDATE fusion_manual_account SET available_cash=available_cash+?,
                       realized_pnl=realized_pnl+?,updated_at=? WHERE account_id=?""",
                    (float(price)*qty-float(fee),pnl,now,aid),
                )
                ManualPaperStopProtectionRepository().reduce_active_stops_fifo(
                    conn,aid,code,qty,now
                )
                reserve_left = float(reserved_cash or 0)
                reserve_qty_left = max(0,int(reserved_qty or 0)-qty)
            new_filled = int(filled)+qty
            status = "filled" if new_filled >= int(requested) else "partial"
            conn.execute(
                """INSERT INTO fusion_manual_fill
                   (fill_id,order_id,bar_at,price,quantity,fee,slippage,created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (fill_id,order_id,bar_at,price,qty,fee,slippage,now),
            )
            conn.execute(
                """UPDATE fusion_manual_order SET filled_quantity=?,reserved_cash=?,
                   reserved_quantity=?,status=?,updated_at=? WHERE order_id=?""",
                (new_filled,reserve_left,reserve_qty_left,status,now,order_id),
            )
            conn.commit()
            return {"filled": True,"fill_id": fill_id,"order_id": order_id,"account_id": aid,
                    "code": code,"side": side,"bar_at": bar_at,"price": price,
                    "quantity": qty,"fee": fee,"status": status}
        except Exception:
            conn.rollback()
            raise

    @staticmethod
    def apply_manual_stop_fill(*, stop_id: str, bar_at: str, open_price: float,
                               stop_price: float, quantity_cap: int, slippage: float,
                               commission: float, min_commission: float,
                               stamp_tax_sell: float) -> dict:
        """Re-read stop and position under one write lock and atomically fill/update cursor."""
        conn = store.connect()
        now = datetime.now(timezone.utc).isoformat()
        fill_id = uuid.uuid4().hex
        try:
            conn.execute("BEGIN IMMEDIATE")
            stop = conn.execute(
                """SELECT parent_order_id,account_id,code,requested_quantity,filled_quantity,status
                   FROM fusion_manual_stop WHERE stop_id=?""", (stop_id,)
            ).fetchone()
            if not stop or stop[5] != "triggered":
                conn.rollback()
                return {"filled": False,"reason": "stop_not_triggered"}
            parent_id,aid,code,requested,filled,_ = stop
            if conn.execute(
                "SELECT 1 FROM fusion_manual_stop_fill WHERE stop_id=? AND bar_at=?",
                (stop_id,bar_at),
            ).fetchone():
                conn.rollback()
                return {"filled": False,"reason": "duplicate_bar"}
            pos = conn.execute(
                """SELECT position_id,quantity,average_cost,entry_fee FROM fusion_manual_position
                   WHERE account_id=? AND code=?""", (aid,code)
            ).fetchone()
            if not pos or int(pos[1]) <= 0:
                conn.execute(
                    """UPDATE fusion_manual_stop SET status='cancelled',last_checked_at=?,
                       updated_at=? WHERE stop_id=?""", (bar_at,now,stop_id)
                )
                conn.commit()
                return {"filled": False,"reason": "position_empty"}
            pid,pqty,avg,entry_fee = pos
            qty = min(max(0,int(requested)-int(filled)),int(quantity_cap),int(pqty))//10*10
            if qty < 10:
                conn.execute(
                    "UPDATE fusion_manual_stop SET last_checked_at=?,updated_at=? WHERE stop_id=?",
                    (bar_at,now,stop_id),
                )
                conn.commit()
                return {"filled": False,"reason": "below_lot"}
            px = max(0.001,min(float(open_price),float(stop_price))*(1-float(slippage)))
            gross = px*qty
            fee = max(gross*float(commission),float(min_commission))+gross*float(stamp_tax_sell)
            allocated = float(entry_fee)*qty/int(pqty)
            pnl = gross-fee-float(avg)*qty-allocated
            conn.execute(
                """UPDATE fusion_manual_position SET quantity=quantity-?,entry_fee=entry_fee-?,
                   last_price=?,realized_pnl=realized_pnl+?,updated_at=? WHERE position_id=?""",
                (qty,allocated,px,pnl,now,pid),
            )
            conn.execute(
                """UPDATE fusion_manual_account SET available_cash=available_cash+?,
                   realized_pnl=realized_pnl+?,updated_at=? WHERE account_id=?""",
                (gross-fee,pnl,now,aid),
            )
            conn.execute(
                """INSERT INTO fusion_manual_stop_fill
                   (fill_id,stop_id,bar_at,price,quantity,fee,slippage,created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (fill_id,stop_id,bar_at,px,qty,fee,slippage,now),
            )
            new_filled = int(filled)+qty
            status = "filled" if new_filled >= int(requested) else "triggered"
            conn.execute(
                """UPDATE fusion_manual_stop SET filled_quantity=?,status=?,last_checked_at=?,
                   updated_at=? WHERE stop_id=?""",
                (new_filled,status,bar_at,now,stop_id),
            )
            conn.commit()
            return {"filled": True,"fill_id": fill_id,"stop_id": stop_id,
                    "parent_order_id": parent_id,"account_id": aid,"code": code,
                    "bar_at": bar_at,"price": px,"quantity": qty,"fee": fee,
                    "status": status,"stop_loss": True}
        except Exception:
            conn.rollback()
            raise



def _manual_paper_aware(value):
    stamp = pd.Timestamp(value)
    return stamp.tz_localize("Asia/Shanghai") if stamp.tzinfo is None else stamp


def match_pending(account_id: str | None = None, period: str = "15",
                  max_participation: float = 0.05) -> dict:
    """只从本地沉淀Bar撮合；不接受前端传入行情，严格禁止信号Bar成交。"""
    ManualPaperLedgerRepository.ensure_schema()
    if period not in ("1","5","15"): raise ValueError("撮合周期仅支持1/5/15分钟")
    participation=FusionPaperLedgerRepository._finite(max_participation,"成交量参与率",0.0001)
    if participation>0.2: raise ValueError("成交量参与率不能超过20%")
    conn=store.connect()
    # 先处理已存在的保护止损，确保触发止损优先于同一轮普通卖单撮合。
    stop_before=_match_stop_losses(conn,period,participation)
    sql="""SELECT order_id,account_id,code,side,limit_price,requested_quantity,
        filled_quantity,reserved_cash,reserved_quantity,signal_at,expires_at,stop_price
        FROM fusion_manual_order WHERE status IN ('pending','partial')"""
    args=[]
    if account_id: sql+=" AND account_id=?"; args.append(account_id)
    orders=conn.execute(sql+" ORDER BY signal_at",args).fetchall()
    fills=[]; no_fill=[]; expired=[]
    for row in orders:
        oid,aid,code,side,limit,requested,filled,reserve,reserve_qty,signal_at,expires_at,stop_price=row
        signal_ts,expiry_ts=_manual_paper_aware(signal_at),_manual_paper_aware(expires_at)
        if pd.Timestamp.now(tz="UTC")>expiry_ts.tz_convert("UTC"):
            ManualPaperLedgerRepository.expire_order(oid)
            expired.append(oid); continue
        bars=store.load_minute("bond",str(code),period)
        if bars is None or bars.empty:
            no_fill.append({"order_id":oid,"reason":"本地没有可用分钟Bar"}); continue
        times=pd.to_datetime(bars["datetime"])
        if times.dt.tz is None: times=times.dt.tz_localize("Asia/Shanghai")
        last=conn.execute("SELECT MAX(bar_at) FROM fusion_manual_fill WHERE order_id=?",(oid,)).fetchone()[0]
        cursor=_manual_paper_aware(last) if last else signal_ts
        mask=(times>cursor)&(times<=expiry_ts)
        remaining=int(requested)-int(filled)
        for idx,bar in bars.loc[mask].iterrows():
            bar_ts=_manual_paper_aware(bar["datetime"])
            if bar_ts<=signal_ts: continue
            # 买入已部分成交后，若后续Bar先触及保护价，不允许继续补买；
            # 交由止损撮合器处理该Bar，避免历史顺序上“先止损、后继续买入”。
            if side=="BUY" and int(filled)>0 and stop_price is not None and float(bar["low"])<=float(stop_price):
                no_fill.append({"order_id":oid,"bar_at":bar_ts.isoformat(),
                                "reason":"部分买入后已触及保护止损，停止剩余买入"})
                break
            metadata={k:bar.get(k) for k in ("volume_source","volume_unit","volume_mode","volume_period")}
            trusted=store.validate_minute_volume_metadata(metadata,period)
            if not trusted.get("trusted"):
                no_fill.append({"order_id":oid,"bar_at":bar_ts.isoformat(),"reason":trusted.get("reason","成交量口径不可信")}); continue
            volume=FusionPaperLedgerRepository._finite(bar.get("volume"),"Bar成交量")
            cap=int(volume*participation)*10
            qty=min(remaining,cap)//10*10
            if qty<10: continue
            op,hi,lo=float(bar["open"]),float(bar["high"]),float(bar["low"])
            if side=="BUY":
                if lo>float(limit): continue
                base_px=min(op,float(limit))
                px=min(base_px*(1+BOND_COST.slippage),float(limit))
            else:
                if hi<float(limit): continue
                base_px=max(op,float(limit))
                px=max(base_px*(1-BOND_COST.slippage),float(limit))
            gross=px*qty
            fee=max(gross*BOND_COST.commission,BOND_COST.min_commission)+gross*BOND_COST.stamp_tax_sell
            now=datetime.now(timezone.utc).isoformat()
            fill_id=uuid.uuid4().hex
            try:
                conn.execute("BEGIN IMMEDIATE")
                current=conn.execute("SELECT filled_quantity,reserved_cash,reserved_quantity,status FROM fusion_manual_order WHERE order_id=?",(oid,)).fetchone()
                if not current or current[3] not in ("pending","partial"): conn.rollback(); break
                old_filled,old_reserve,old_res_qty,_=current
                left=int(requested)-int(old_filled); qty=min(qty,left)//10*10
                if qty<10: conn.rollback(); break
                gross=px*qty; fee=max(gross*BOND_COST.commission,BOND_COST.min_commission)+gross*BOND_COST.stamp_tax_sell
                if side=="BUY":
                    reserve_part=float(old_reserve)*qty/max(left,1); actual=gross+fee
                    if actual>reserve_part+0.02:
                        conn.rollback(); no_fill.append({"order_id":oid,"bar_at":bar_ts.isoformat(),"reason":"冻结资金不足以覆盖成交"}); break
                    conn.execute("""UPDATE fusion_manual_account SET frozen_cash=MAX(0,frozen_cash-?),
                        available_cash=available_cash+?-?,updated_at=? WHERE account_id=?""",(reserve_part,reserve_part,actual,now,aid))
                    pos=conn.execute("SELECT position_id,quantity,average_cost,entry_fee FROM fusion_manual_position WHERE account_id=? AND code=?",(aid,code)).fetchone()
                    if pos:
                        pid,pqty,avg,old_fee=pos; new_qty=int(pqty)+qty
                        new_avg=(float(avg)*int(pqty)+px*qty)/new_qty
                        conn.execute("UPDATE fusion_manual_position SET quantity=?,average_cost=?,entry_fee=entry_fee+?,last_price=?,updated_at=? WHERE position_id=?",(new_qty,new_avg,fee,px,now,pid))
                    else:
                        pid=uuid.uuid4().hex
                        conn.execute("""INSERT INTO fusion_manual_position
                            (position_id,account_id,code,quantity,average_cost,entry_fee,last_price,realized_pnl,opened_at,updated_at)
                            VALUES (?,?,?,?,?,?,?,0,?,?)""",(pid,aid,code,qty,px,fee,px,bar_ts.isoformat(),now))
                    stop_price_row=conn.execute(
                        "SELECT stop_price FROM fusion_manual_order WHERE order_id=?", (oid,)
                    ).fetchone()
                    if stop_price_row and stop_price_row[0] is not None:
                        stop_row=conn.execute(
                            "SELECT stop_id FROM fusion_manual_stop WHERE parent_order_id=?", (oid,)
                        ).fetchone()
                        if stop_row:
                            conn.execute("""UPDATE fusion_manual_stop SET requested_quantity=requested_quantity+?,
                                last_checked_at=?,updated_at=? WHERE stop_id=?""",
                                (qty,bar_ts.isoformat(),now,stop_row[0]))
                        else:
                            conn.execute("""INSERT INTO fusion_manual_stop
                                (stop_id,parent_order_id,account_id,code,stop_price,requested_quantity,
                                 filled_quantity,status,last_checked_at,created_at,updated_at)
                                VALUES (?,?,?,?,?,?,0,'active',?,?,?)""",
                                (uuid.uuid4().hex,oid,aid,code,float(stop_price_row[0]),qty,bar_ts.isoformat(),now,now))
                else:
                    pos=conn.execute("SELECT position_id,quantity,average_cost,entry_fee FROM fusion_manual_position WHERE account_id=? AND code=?",(aid,code)).fetchone()
                    if not pos or int(pos[1])<qty:
                        conn.rollback(); no_fill.append({"order_id":oid,"reason":"持仓不足，拒绝卖出成交"}); break
                    pid,pqty,avg,entry_fee=pos; allocated=float(entry_fee)*qty/int(pqty)
                    pnl=gross-fee-float(avg)*qty-allocated
                    conn.execute("UPDATE fusion_manual_position SET quantity=quantity-?,entry_fee=entry_fee-?,last_price=?,realized_pnl=realized_pnl+?,updated_at=? WHERE position_id=?",(qty,allocated,px,pnl,now,pid))
                    conn.execute("UPDATE fusion_manual_account SET available_cash=available_cash+?,realized_pnl=realized_pnl+?,updated_at=? WHERE account_id=?",(gross-fee,pnl,now,aid))
                    # Stop protection quantities are reduced FIFO in the same sell-fill transaction.
                    from infrastructure.repositories.manual_paper_stop_protection import (
                        ManualPaperStopProtectionRepository,
                    )
                    ManualPaperStopProtectionRepository().reduce_active_stops_fifo(
                        conn, aid, code, qty, now
                    )
                conn.execute("""INSERT INTO fusion_manual_fill
                    (fill_id,order_id,bar_at,price,quantity,fee,slippage,created_at)
                    VALUES (?,?,?,?,?,?,?,?)""",(fill_id,oid,bar_ts.isoformat(),px,qty,fee,BOND_COST.slippage,now))
                new_filled=int(old_filled)+qty
                new_reserve=max(0.0,float(old_reserve)-(reserve_part if side=="BUY" else 0.0))
                new_res_qty=max(0,int(old_res_qty)-(qty if side=="SELL" else 0))
                status="filled" if new_filled>=int(requested) else "partial"
                conn.execute("""UPDATE fusion_manual_order SET filled_quantity=?,reserved_cash=?,
                    reserved_quantity=?,status=?,updated_at=? WHERE order_id=?""",(new_filled,new_reserve,new_res_qty,status,now,oid))
                conn.commit()
                fills.append({"order_id":oid,"fill_id":fill_id,"code":code,"side":side,
                    "bar_at":bar_ts.isoformat(),"price":px,"quantity":qty,"fee":fee})
                filled=new_filled
                remaining=int(requested)-new_filled
                if remaining<=0: break
            except Exception:
                conn.rollback(); raise
    stop_after=_match_stop_losses(conn,period,participation)
    stop_result={
        "fills":stop_before["fills"]+stop_after["fills"],
        "triggered":stop_before["triggered"]+stop_after["triggered"],
        "warnings":stop_before["warnings"]+stop_after["warnings"],
        "filled_count":stop_before["filled_count"]+stop_after["filled_count"],
        "triggered_count":stop_before["triggered_count"]+stop_after["triggered_count"],
    }
    return {"fills":fills,"stop_loss":stop_result,"no_fill":no_fill,"expired":expired,
            "filled_count":len(fills),"expired_count":len(expired),
            "stop_filled_count":stop_result["filled_count"]}


def _match_stop_losses(conn, period: str, participation: float) -> dict:
    """监控买入成交后的保护止损；触价后按本地Bar与成交量上限模拟卖出。"""
    stops=conn.execute(
        """SELECT stop_id,parent_order_id,account_id,code,stop_price,requested_quantity,
                  filled_quantity,status,last_checked_at
           FROM fusion_manual_stop WHERE status IN ('active','triggered')
           ORDER BY created_at"""
    ).fetchall()
    stop_fills=[]; triggered=[]; warnings=[]
    for row in stops:
        stop_id,parent_id,aid,code,stop_price,requested,filled,status,last_checked=row
        bars=store.load_minute("bond",str(code),period)
        if bars is None or bars.empty:
            warnings.append({"stop_id":stop_id,"reason":"本地无分钟Bar，止损无法判断"})
            continue
        times=pd.to_datetime(bars["datetime"])
        if times.dt.tz is None:
            times=times.dt.tz_localize("Asia/Shanghai")
        cursor=_manual_paper_aware(last_checked) if last_checked else None
        candidates=bars.loc[times>cursor] if cursor is not None else bars
        for _,bar in candidates.iterrows():
            bar_ts=_manual_paper_aware(bar["datetime"])
            op=float(bar["open"]); lo=float(bar["low"])
            is_triggered=status=="triggered" or lo<=float(stop_price)
            if not is_triggered:
                conn.execute("UPDATE fusion_manual_stop SET last_checked_at=?,updated_at=? WHERE stop_id=?",
                             (bar_ts.isoformat(),datetime.now(timezone.utc).isoformat(),stop_id))
                conn.commit()
                last_checked=bar_ts.isoformat()
                continue
            if status!="triggered":
                status="triggered"
                triggered.append({"stop_id":stop_id,"code":code,"stop_price":float(stop_price),
                                  "triggered_at":bar_ts.isoformat()})
                # 止损优先于尚未成交的普通卖单，释放其冻结数量，防止重复卖出。
                pending=conn.execute(
                    """SELECT order_id,reserved_quantity FROM fusion_manual_order
                       WHERE account_id=? AND code=? AND side='SELL' AND status IN ('pending','partial')""",
                    (aid,code),
                ).fetchall()
                for order_id,reserved in pending:
                    conn.execute(
                        "UPDATE fusion_manual_order SET status='cancelled',reserved_quantity=0,updated_at=? WHERE order_id=?",
                        (datetime.now(timezone.utc).isoformat(),order_id),
                    )
                conn.execute(
                    "UPDATE fusion_manual_stop SET status='triggered',triggered_at=?,last_checked_at=?,updated_at=? WHERE stop_id=?",
                    (bar_ts.isoformat(),bar_ts.isoformat(),datetime.now(timezone.utc).isoformat(),stop_id),
                )
                conn.commit()
            # 保护止损触发后，撤销关联买单尚未成交的余量并释放冻结资金。
            parent=conn.execute(
                "SELECT side,status,reserved_cash FROM fusion_manual_order WHERE order_id=?",
                (parent_id,),
            ).fetchone()
            if parent and parent[0]=="BUY" and parent[1] in ("pending","partial"):
                release=max(0.0,float(parent[2] or 0))
                now_cancel=datetime.now(timezone.utc).isoformat()
                if release>0:
                    conn.execute(
                        """UPDATE fusion_manual_account SET available_cash=available_cash+?,
                           frozen_cash=MAX(0,frozen_cash-?),updated_at=? WHERE account_id=?""",
                        (release,release,now_cancel,aid),
                    )
                conn.execute(
                    """UPDATE fusion_manual_order SET status='cancelled',reserved_cash=0,
                       updated_at=? WHERE order_id=?""",
                    (now_cancel,parent_id),
                )
                conn.commit()
            metadata={k:bar.get(k) for k in ("volume_source","volume_unit","volume_mode","volume_period")}
            trusted=store.validate_minute_volume_metadata(metadata,period)
            if not trusted.get("trusted"):
                warnings.append({"stop_id":stop_id,"bar_at":bar_ts.isoformat(),
                                 "reason":trusted.get("reason","成交量口径不可信")})
                conn.execute("UPDATE fusion_manual_stop SET last_checked_at=?,updated_at=? WHERE stop_id=?",
                             (bar_ts.isoformat(),datetime.now(timezone.utc).isoformat(),stop_id))
                conn.commit()
                last_checked=bar_ts.isoformat()
                continue
            volume=FusionPaperLedgerRepository._finite(bar.get("volume"),"止损Bar成交量")
            cap=int(volume*participation)*10
            position=conn.execute(
                "SELECT position_id,quantity,average_cost,entry_fee FROM fusion_manual_position WHERE account_id=? AND code=?",
                (aid,code),
            ).fetchone()
            if not position or int(position[1])<=0:
                conn.execute("UPDATE fusion_manual_stop SET status='cancelled',last_checked_at=?,updated_at=? WHERE stop_id=?",
                             (bar_ts.isoformat(),datetime.now(timezone.utc).isoformat(),stop_id))
                conn.commit()
                break
            available=int(position[1])
            qty=min(int(requested)-int(filled),cap,available)//10*10
            if qty<10:
                conn.execute("UPDATE fusion_manual_stop SET last_checked_at=?,updated_at=? WHERE stop_id=?",
                             (bar_ts.isoformat(),datetime.now(timezone.utc).isoformat(),stop_id))
                conn.commit()
                last_checked=bar_ts.isoformat()
                continue
            # 跳空低开按开盘价止损；普通跌破按止损价，另扣除不利滑点。
            base_px=min(op,float(stop_price))
            px=max(0.001,base_px*(1-BOND_COST.slippage))
            gross=px*qty
            fee=max(gross*BOND_COST.commission,BOND_COST.min_commission)+gross*BOND_COST.stamp_tax_sell
            now=datetime.now(timezone.utc).isoformat()
            try:
                # Serialize competing stop workers and ordinary sells before reading
                # the authoritative stop/position quantities used by this fill.
                conn.execute("BEGIN IMMEDIATE")
                current_stop=conn.execute(
                    """SELECT requested_quantity,filled_quantity,status
                       FROM fusion_manual_stop WHERE stop_id=?""", (stop_id,)
                ).fetchone()
                if not current_stop or current_stop[2] not in ("triggered", "active"):
                    conn.rollback()
                    break
                duplicate=conn.execute(
                    "SELECT 1 FROM fusion_manual_stop_fill WHERE stop_id=? AND bar_at=? LIMIT 1",
                    (stop_id,bar_ts.isoformat()),
                ).fetchone()
                if duplicate:
                    conn.rollback()
                    last_checked=bar_ts.isoformat()
                    continue
                current_requested,current_filled,current_status=current_stop
                current_position=conn.execute(
                    """SELECT position_id,quantity,average_cost,entry_fee
                       FROM fusion_manual_position WHERE account_id=? AND code=?""",
                    (aid,code),
                ).fetchone()
                if not current_position or int(current_position[1])<=0:
                    conn.execute(
                        """UPDATE fusion_manual_stop SET status='cancelled',last_checked_at=?,
                           updated_at=? WHERE stop_id=? AND status IN ('active','triggered')""",
                        (bar_ts.isoformat(),now,stop_id),
                    )
                    conn.commit()
                    break
                pid,pqty,avg,entry_fee=current_position
                current_available=int(pqty)
                current_remaining=max(0,int(current_requested)-int(current_filled))
                qty=min(current_remaining,cap,current_available)//10*10
                if qty<10:
                    conn.execute(
                        """UPDATE fusion_manual_stop SET last_checked_at=?,updated_at=?
                           WHERE stop_id=? AND status IN ('active','triggered')""",
                        (bar_ts.isoformat(),now,stop_id),
                    )
                    conn.commit()
                    last_checked=bar_ts.isoformat()
                    continue
                # Recalculate all cost allocation from the locked, current position.
                base_px=min(op,float(stop_price))
                px=max(0.001,base_px*(1-BOND_COST.slippage))
                gross=px*qty
                fee=max(gross*BOND_COST.commission,BOND_COST.min_commission)+gross*BOND_COST.stamp_tax_sell
                allocated=float(entry_fee)*qty/current_available
                pnl=gross-fee-float(avg)*qty-allocated
                conn.execute(
                    """UPDATE fusion_manual_position SET quantity=quantity-?,entry_fee=entry_fee-?,
                       last_price=?,realized_pnl=realized_pnl+?,updated_at=? WHERE position_id=?""",
                    (qty,allocated,px,pnl,now,pid),
                )
                conn.execute(
                    """UPDATE fusion_manual_account SET available_cash=available_cash+?,
                       realized_pnl=realized_pnl+?,updated_at=? WHERE account_id=?""",
                    (gross-fee,pnl,now,aid),
                )
                conn.execute(
                    """INSERT INTO fusion_manual_stop_fill
                       (fill_id,stop_id,bar_at,price,quantity,fee,slippage,created_at)
                       VALUES (?,?,?,?,?,?,?,?)""",
                    (uuid.uuid4().hex,stop_id,bar_ts.isoformat(),px,qty,fee,BOND_COST.slippage,now),
                )
                new_filled=int(current_filled)+qty
                new_status="filled" if new_filled>=int(current_requested) else "triggered"
                conn.execute(
                    """UPDATE fusion_manual_stop SET filled_quantity=?,status=?,last_checked_at=?,updated_at=?
                       WHERE stop_id=?""",
                    (new_filled,new_status,bar_ts.isoformat(),now,stop_id),
                )
                conn.commit()
                filled=new_filled; requested=int(current_requested)
                status=new_status; last_checked=bar_ts.isoformat()
                stop_fills.append({"stop_id":stop_id,"parent_order_id":parent_id,"code":code,
                    "side":"SELL","bar_at":bar_ts.isoformat(),"price":px,"quantity":qty,
                    "fee":fee,"stop_loss":True})
                if status=="filled": break
            except Exception:
                conn.rollback()
                raise
    return {"fills":stop_fills,"triggered":triggered,"warnings":warnings,
            "filled_count":len(stop_fills),"triggered_count":len(triggered)}




ManualPaperLedgerRepository.match_pending = staticmethod(match_pending)
ManualPaperLedgerRepository._match_stop_losses = staticmethod(_match_stop_losses)

__all__ = ["ManualPaperLedgerRepository", "match_pending", "_match_stop_losses"]
