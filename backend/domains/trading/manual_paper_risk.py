"""Pure sizing policy for manual-paper buy orders.

The policy is independent of SQL and account persistence. The repository supplies
an equity snapshot read under its write transaction and the configured cost model.
"""
from __future__ import annotations

from .order_risk import buy_budget


def assess_manual_buy_risk(
    *,
    equity: float,
    limit_price: float,
    stop_price: float,
    quantity: int,
    commission_rate: float,
    slippage_rate: float,
) -> dict:
    """Calculate the 2%-of-equity stop-loss budget and maximum 10-bond lot size."""
    if type(quantity) is not int or quantity < 0:
        raise ValueError("委托数量必须是非负整数")
    result = buy_budget(
        equity=equity, price=limit_price, stop=stop_price,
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
    }


__all__ = ["assess_manual_buy_risk"]
