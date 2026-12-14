"""Full double-entry consistency audit for a single run-scoped paper ledger.

This module is read-only. It never repairs balances or mutates ledger rows.
"""
from __future__ import annotations

import json
import math
from typing import Any


def _close(left: float, right: float) -> bool:
    return math.isclose(float(left), float(right), rel_tol=1e-9, abs_tol=0.02)


def audit_run(conn, run_id: str) -> dict[str, Any]:
    blockers: list[str] = []
    account = conn.execute(
        """SELECT initial_cash,available_cash,frozen_cash,realized_pnl
           FROM strategy_run_ledger_account WHERE run_id=?""", (run_id,)
    ).fetchone()
    if not account:
        return {"run_id": run_id, "ready": False, "blockers": ["独立模拟账户不存在"]}
    try:
        initial_cash, available, frozen, realized = map(float, account)
    except (TypeError, ValueError, OverflowError):
        return {
            "run_id": run_id, "ready": False,
            "blockers": ["账户资金字段无法转换为数值"],
        }
    if not all(math.isfinite(v) for v in (initial_cash, available, frozen, realized)) or initial_cash <= 0 or available < -0.02 or frozen < -0.02:
        blockers.append("账户资金字段存在非有限值、初始资金非正或可用/冻结资金为负")

    orders = conn.execute(
        """SELECT order_id,code,side,status,quantity,filled,payload_json
           FROM strategy_run_ledger_order WHERE run_id=? ORDER BY rowid""", (run_id,)
    ).fetchall()
    order_by_id = {}
    expected_frozen = 0.0
    for row in orders:
        order_id, code, side, status, quantity, filled, raw = row
        order_id = str(order_id)
        if order_id in order_by_id:
            blockers.append(f"委托{order_id}出现重复主键投影")
        order_by_id[order_id] = row
        try:
            quantity, filled = int(quantity), int(filled)
            if quantity <= 0 or filled < 0 or filled > quantity:
                blockers.append(f"委托{order_id}委托数量/成交数量越界")
            if side not in ("BUY", "SELL"):
                blockers.append(f"委托{order_id}方向非法")
            if status == "filled" and filled != quantity:
                blockers.append(f"委托{order_id}状态为filled但成交数量未达到委托数量")
            if status in ("pending", "partially_filled") and filled >= quantity:
                blockers.append(f"委托{order_id}仍处于活动状态但剩余数量为零")
            if status == "partially_filled" and not 0 < filled < quantity:
                blockers.append(f"委托{order_id}部分成交状态与数量不一致")
            if side == "BUY" and status in ("pending", "partially_filled"):
                payload = json.loads(raw or "{}")
                total = float(payload.get("reserved_cash") or 0)
                remaining = float(payload.get(
                    "reserved_cash_remaining",
                    total * max(0, quantity-filled) / quantity if quantity > 0 else 0,
                ))
                if not math.isfinite(total) or total <= 0 or not math.isfinite(remaining) or remaining < -0.02:
                    raise ValueError("invalid reservation")
                expected_frozen += remaining
        except (TypeError, ValueError, json.JSONDecodeError, ZeroDivisionError):
            blockers.append(f"委托{order_id}缺少可核算的数量或买入冻结资金快照")

    fills = conn.execute(
        """SELECT fill_id,order_id,code,side,quantity,price,fee,occurred_at
           FROM strategy_run_ledger_fill WHERE run_id=? ORDER BY occurred_at,rowid""",
        (run_id,),
    ).fetchall()
    fill_ids: set[str] = set()
    fill_qty_by_order: dict[str, int] = {}
    by_code: dict[str, list[tuple]] = {}
    cash_flow = 0.0
    for fill in fills:
        fill_id, order_id, code, side, quantity, price, fee, occurred_at = fill
        fill_id, order_id, code = str(fill_id), str(order_id), str(code)
        if fill_id in fill_ids:
            blockers.append(f"成交{fill_id}重复")
        fill_ids.add(fill_id)
        try:
            quantity, price, fee = int(quantity), float(price), float(fee)
            if quantity <= 0 or not math.isfinite(price) or price <= 0 or not math.isfinite(fee) or fee < 0:
                raise ValueError("invalid fill")
        except (TypeError, ValueError):
            blockers.append(f"成交{fill_id}数量、价格或费用无效")
            continue
        order = order_by_id.get(order_id)
        if order is None:
            blockers.append(f"成交{fill_id}引用不存在的委托{order_id}")
        elif str(order[1]) != code or str(order[2]) != str(side):
            blockers.append(f"成交{fill_id}与委托{order_id}的代码/方向不一致")
        fill_qty_by_order[order_id] = fill_qty_by_order.get(order_id, 0) + quantity
        by_code.setdefault(code, []).append((str(side), quantity, price, fee, fill_id, occurred_at))
        if side == "BUY":
            cash_flow -= price * quantity + fee
        elif side == "SELL":
            cash_flow += price * quantity - fee
        else:
            blockers.append(f"成交{fill_id}方向非法")

    for order_id, order in order_by_id.items():
        try:
            persisted_filled = int(order[5])
        except (TypeError, ValueError, OverflowError):
            blockers.append(f"委托{order_id}账面成交数量无法核算")
            continue
        if persisted_filled != fill_qty_by_order.get(order_id, 0):
            blockers.append(f"委托{order_id}已成交数量与成交明细汇总不一致")

    # Rebuild moving-average cost, remaining entry fees, and realized PnL
    # in persisted fill order. This mirrors record_fill's accounting semantics.
    expected_positions: dict[str, dict[str, float | int | str]] = {}
    expected_realized = 0.0
    for code, code_fills in by_code.items():
        quantity = 0
        average = 0.0
        entry_fee = 0.0
        for side, fill_qty, price, fee, fill_id, occurred_at in code_fills:
            if side == "BUY":
                new_qty = quantity + fill_qty
                average = ((average * quantity) + price * fill_qty) / new_qty
                quantity = new_qty
                entry_fee += fee
            elif side == "SELL":
                if fill_qty > quantity:
                    blockers.append(f"{code}成交{fill_id}卖出数量超过此前持仓")
                    continue
                fee_share = entry_fee * fill_qty / quantity if quantity else 0.0
                expected_realized += (price-average) * fill_qty - fee_share - fee
                entry_fee = max(0.0, entry_fee-fee_share)
                quantity -= fill_qty
                if quantity == 0:
                    # V1 ledger retains the last average entry price on a closed
                    # position row for historical inspection; only cost and fees
                    # return to zero. A later BUY starts a fresh cost basis.
                    entry_fee = 0.0
        expected_positions[code] = {
            "quantity": quantity, "avg_price": average,
            "amount": average * quantity, "entry_fee": entry_fee,
            "status": "open" if quantity > 0 else "closed",
        }

    position_rows = conn.execute(
        """SELECT code,quantity,avg_price,amount,entry_fee,status
           FROM strategy_run_ledger_position WHERE run_id=?""", (run_id,)
    ).fetchall()
    actual_positions = {str(row[0]): row for row in position_rows}
    for code, expected in expected_positions.items():
        actual = actual_positions.get(code)
        if actual is None:
            blockers.append(f"{code}存在成交明细但缺少持仓账本记录")
            continue
        try:
            actual_quantity = int(actual[1])
        except (TypeError, ValueError, OverflowError):
            blockers.append(f"{code}持仓数量无法核算")
            actual_quantity = None
        if actual_quantity != int(expected["quantity"]):
            blockers.append(f"{code}持仓数量与成交明细不一致")
        for index, key in ((2, "avg_price"), (3, "amount"), (4, "entry_fee")):
            try:
                actual_value = float(actual[index])
                if not math.isfinite(actual_value) or not _close(actual_value, float(expected[key])):
                    blockers.append(f"{code}持仓{key}与成交重算结果不一致")
            except (TypeError, ValueError, OverflowError):
                blockers.append(f"{code}持仓{key}无法核算")
        if str(actual[5]) != str(expected["status"]):
            blockers.append(f"{code}持仓状态与成交重算结果不一致")
    for code in actual_positions.keys() - expected_positions.keys():
        blockers.append(f"{code}存在没有对应成交明细的持仓账本记录")

    expected_cash = initial_cash + cash_flow
    if not _close(available + frozen, expected_cash):
        blockers.append(
            f"现金余额不平（可用+冻结={available+frozen:.2f}，初始资金+成交现金流={expected_cash:.2f}）"
        )
    if not _close(frozen, expected_frozen):
        blockers.append(
            f"冻结资金不平（账面={frozen:.2f}，活动买单预留={expected_frozen:.2f}）"
        )
    if not _close(realized, expected_realized):
        blockers.append(
            f"已实现盈亏不平（账面={realized:.2f}，成交重算={expected_realized:.2f}）"
        )

    equity_rows = conn.execute(
        """SELECT snapshot_at,cash,market_value,equity,drawdown_pct
           FROM strategy_run_ledger_equity WHERE run_id=? ORDER BY snapshot_at""",
        (run_id,),
    ).fetchall()
    for snapshot_at, cash_value, market_value, equity_value, drawdown_pct in equity_rows:
        try:
            cash_value, market_value = float(cash_value), float(market_value)
            equity_value, drawdown_pct = float(equity_value), float(drawdown_pct)
            if not all(math.isfinite(value) for value in (
                cash_value, market_value, equity_value, drawdown_pct,
            )):
                raise ValueError("non-finite")
            if cash_value < -0.02 or market_value < -0.02 or not 0 <= drawdown_pct <= 100:
                blockers.append(f"权益快照{snapshot_at}包含负现金/负市值或非法回撤")
            if not _close(equity_value, cash_value + market_value):
                blockers.append(f"权益快照{snapshot_at}的 equity 与 cash+market_value 不平")
        except (TypeError, ValueError):
            blockers.append(f"权益快照{snapshot_at}包含不可核算字段")

    event_rows = conn.execute(
        """SELECT event_type,payload_json FROM strategy_run_ledger_event
           WHERE run_id=? AND event_type='FILL_APPLIED'""", (run_id,)
    ).fetchall()
    event_fill_ids = []
    for event_type, raw in event_rows:
        try:
            event_fill_ids.append(str(json.loads(raw or "{}").get("fill_id") or ""))
        except (TypeError, ValueError, json.JSONDecodeError):
            event_fill_ids.append("")
    if len(event_fill_ids) != len(set(event_fill_ids)) or set(event_fill_ids) != fill_ids:
        blockers.append("FILL_APPLIED事件与成交明细未形成一一对应关系")

    return {
        "run_id": run_id, "ready": not blockers, "blockers": blockers,
        "available_cash": available, "frozen_cash": frozen,
        "expected_frozen_cash": round(expected_frozen, 2),
        "expected_cash": round(expected_cash, 2),
        "expected_realized_pnl": round(expected_realized, 2),
        "fill_count": len(fills), "order_count": len(orders),
        "position_count": len(position_rows), "equity_snapshot_count": len(equity_rows),
        "active_order_count": sum(
            1 for row in orders if row[3] in ("pending", "partially_filled")
        ),
        "paper_only": True,
    }
