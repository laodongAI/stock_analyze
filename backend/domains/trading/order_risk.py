"""Read-only stop-risk budget shared by convertible bond buy paths."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation


def as_decimal(raw, label: str) -> Decimal:
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{label}必须是有效数字") from exc
    if not value.is_finite():
        raise ValueError(f"{label}必须是有限数字")
    return value


@dataclass(frozen=True, slots=True)
class BuyBudget:
    equity: Decimal
    budget: Decimal
    risk_per_bond: Decimal
    max_quantity: int
    remaining_budget: Decimal


def buy_budget(*, equity, price, stop, commission_rate, slippage_rate,
               risk_fraction=Decimal("0.02"), buffer_rate=0, lot_size: int = 10, reserved_risk=0) -> BuyBudget:
    """Rates are fractions. Charge both legs at entry notional before flooring lots."""
    equity = max(Decimal(0), as_decimal(equity, "账户权益"))
    price = as_decimal(price, "委托价格")
    stop = as_decimal(stop, "止损价格")
    if not 0 < stop < price:
        raise ValueError("买入止损价必须大于0且低于委托限价")
    commission = as_decimal(commission_rate, "佣金费率")
    slippage = as_decimal(slippage_rate, "滑点费率")
    buffer = as_decimal(buffer_rate, "成本缓冲")
    if min(commission, slippage, buffer) < 0:
        raise ValueError("佣金和滑点费率及成本缓冲不能为负数")
    if max(commission, slippage, buffer) >= 1:
        raise ValueError("成本费率必须低于100%")
    fraction = as_decimal(risk_fraction, "单笔风险比例")
    if not 0 < fraction <= Decimal("0.02"):
        raise ValueError("单笔风险比例必须大于0且不超过2%")
    if type(lot_size) is not int or lot_size <= 0:
        raise ValueError("每手数量必须是正整数")
    budget = equity * fraction
    unit_risk = price - stop + price * (2 * (commission + slippage) + buffer)
    reserved = as_decimal(reserved_risk, "已占风险额度")
    if reserved < 0:
        raise ValueError("已占风险额度不能为负数")
    remaining = max(Decimal(0), budget - reserved)
    capacity = int(remaining // (unit_risk * lot_size)) * lot_size
    return BuyBudget(equity, budget, unit_risk, capacity, remaining)
