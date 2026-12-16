"""Pure sizing policy for manual-paper buy orders.

The policy is independent of SQL and account persistence. The repository supplies
an equity snapshot read under its write transaction and the configured cost model.
"""
from __future__ import annotations

import math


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
    values = {
        "账户权益": equity,
        "委托价格": limit_price,
        "止损价格": stop_price,
        "佣金费率": commission_rate,
        "滑点费率": slippage_rate,
    }
    normalized = {}
    for label, raw in values.items():
        try:
            value = float(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{label}必须是有效数字") from exc
        if not math.isfinite(value):
            raise ValueError(f"{label}必须是有限数字")
        normalized[label] = value

    equity_value = max(0.0, normalized["账户权益"])
    price = normalized["委托价格"]
    stop = normalized["止损价格"]
    if price <= 0 or stop <= 0 or stop >= price:
        raise ValueError("买入止损价必须大于0且低于委托限价")
    if normalized["佣金费率"] < 0 or normalized["滑点费率"] < 0:
        raise ValueError("佣金和滑点费率不能为负数")
    qty = int(quantity)
    if qty < 0:
        raise ValueError("委托数量不能为负数")

    budget = equity_value * 0.02
    cost_buffer = price * (
        2 * normalized["佣金费率"] + 2 * normalized["滑点费率"] + 0.0001
    )
    risk_per_bond = (price - stop) + cost_buffer
    max_quantity = int(budget / risk_per_bond / 10) * 10 if risk_per_bond > 0 else 0
    risk_amount = risk_per_bond * qty
    risk_pct = risk_amount / equity_value if equity_value > 0 else 1.0
    return {
        "equity": round(equity_value, 2),
        "risk_budget": round(budget, 2),
        "risk_per_bond": round(risk_per_bond, 6),
        "risk_amount": round(risk_amount, 2),
        "risk_pct": round(risk_pct, 8),
        "max_quantity": max_quantity,
    }


__all__ = ["assess_manual_buy_risk"]
