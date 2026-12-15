# -*- coding: utf-8 -*-
"""Infrastructure persistence adapter for independent manual-paper accounts."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from stock_analysis import store
from stock_analysis.config import BOND_COST
from infrastructure.repositories.fusion_paper_ledger import FusionPaperLedgerRepository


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


__all__ = ["ManualPaperLedgerRepository"]
