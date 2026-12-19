"""Pure sizing policy for manual-paper buy orders.

The policy is independent of SQL and account persistence. The repository supplies
an equity snapshot read under its write transaction and the configured cost model.
"""
from __future__ import annotations

from decimal import Decimal

from .account_risk import assess_account
from .order_risk import as_decimal, buy_budget


def manual_reservations(*, code, available_cash, frozen_cash, positions, orders, stops,
                        commission_rate, slippage_rate):
    """Reconcile account cash and count each same-bond unit just once.

    Pending quantities are priced at their limits. Filled units belong to the
    outstanding protective stops, including after a parent cancellation.
    """
    position_value = Decimal(0)
    held = {}
    for symbol, quantity, mark in positions:
        price = as_decimal(mark, "持仓估值")
        if type(quantity) is not int or quantity <= 0 or price <= 0 or symbol in held:
            raise ValueError("持仓估值不可用")
        position_value += quantity * price
        held[symbol] = (quantity, price)

    def remaining(requested, filled):
        if (type(requested) is not int or type(filled) is not int or not 0 <= filled < requested
                or requested % 10 or filled % 10):
            raise ValueError("在途或保护数量异常")
        return requested - filled

    reservations = {}
    pending_orders = []
    for symbol, price, stop, requested, filled, reserve, status in orders:
        qty = remaining(requested, filled)
        if status not in {"pending", "partial"} or (status == "partial") != (filled > 0):
            raise ValueError("在途买单状态未知")
        amount = as_decimal(reserve, "买单冻结资金")
        rate = (Decimal("1.0001") + as_decimal(commission_rate, "佣金费率")
                + as_decimal(slippage_rate, "滑点费率"))
        if abs(amount - as_decimal(price, "委托限价") * qty * rate) > Decimal("0.000001"):
            raise ValueError("买单预留与剩余数量及成本不符")
        reservations[symbol] = reservations.get(symbol, Decimal(0)) + amount
        pending_orders.append((symbol, price, stop, qty))
    held_qty, mark = held.get(code, (0, Decimal(0)))
    assessment = assess_account(
        cash=available_cash, cash_includes_frozen=False, frozen_cash=frozen_cash,
        reservations=reservations, symbol=code, position_value=position_value,
        symbol_value=held_qty * mark,
    )

    def unit(price, stop):
        return buy_budget(equity=assessment.equity, price=price, stop=stop, commission_rate=commission_rate,
                          slippage_rate=slippage_rate, buffer_rate=0.0001).risk_per_bond

    pending = protected = Decimal(0)
    for symbol, price, stop, qty in pending_orders:
        risk = unit(price, stop) * qty
        if symbol == code:
            pending += risk
    protected_qty = 0
    for status, requested, filled, stop, limit, parent_filled in stops:
        if status != "active" or mark <= as_decimal(stop, "保护止损价"):
            raise ValueError("保护止损已触发或状态未知")
        qty = remaining(requested, filled)
        if type(parent_filled) is not int or requested > parent_filled:
            raise ValueError("保护数量与原始成交不符")
        protected_qty += qty
        protected += unit(max(mark, as_decimal(limit, "原委托限价")), stop) * qty
    if held_qty != protected_qty:
        raise ValueError("持仓与保护止损数量不一致")
    return assessment, pending, protected


def assess_manual_buy_risk(
    *,
    equity: float,
    limit_price: float,
    stop_price: float,
    quantity: int,
    commission_rate: float,
    slippage_rate: float,
    pending_risk: Decimal = Decimal(0),
    protected_risk: Decimal = Decimal(0),
) -> dict:
    """Calculate the 2%-of-equity stop-loss budget and maximum 10-bond lot size."""
    if type(quantity) is not int or quantity < 0:
        raise ValueError("委托数量必须是非负整数")
    if min(pending_risk, protected_risk) < 0:
        raise ValueError("风险占用不能为负数")
    result = buy_budget(
        equity=equity, price=limit_price, stop=stop_price, reserved_risk=pending_risk + protected_risk,
        commission_rate=commission_rate, slippage_rate=slippage_rate, buffer_rate=0.0001,
    )
    risk_amount = result.risk_per_bond * quantity
    return {
        "equity": float(round(result.equity, 2)),
        "risk_budget": float(round(result.budget, 2)),
        "risk_per_bond": float(round(result.risk_per_bond, 6)),
        "risk_amount": float(round(risk_amount, 2)),
        "risk_pct": float(round(risk_amount / result.equity, 8)) if result.equity else 1.0,
        "max_quantity": result.max_quantity,
        "pending_risk": str(pending_risk),
        "protected_risk": str(protected_risk),
        "remaining_budget_before_order": str(result.remaining_budget),
        "new_risk": str(risk_amount),
    }


__all__ = ["assess_manual_buy_risk", "manual_reservations"]
