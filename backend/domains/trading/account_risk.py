"""Read-only account exposure, independent of ledger cash storage conventions."""
from dataclasses import dataclass
from decimal import Decimal
from math import fsum

from .order_risk import as_decimal


@dataclass(frozen=True, slots=True)
class AccountRisk:
    equity: Decimal
    available_cash: Decimal
    frozen_cash: Decimal
    position_value: Decimal
    symbol_value: Decimal
    symbol_frozen: Decimal

    @property
    def total_exposure(self):
        return self.position_value + self.frozen_cash

    def percentages(self):
        return {
            "single_bond_position_pct": float((self.symbol_value + self.symbol_frozen) * 100 / self.equity),
            "total_position_pct": float(self.total_exposure * 100 / self.equity),
        }

    def evidence(self):
        return {"basis": "marked_positions_plus_reserved_buys_v1",
                "equity": str(self.equity), "available_cash": str(self.available_cash),
                "frozen_cash": str(self.frozen_cash), "position_value": str(self.position_value),
                "symbol_value": str(self.symbol_value), "symbol_frozen": str(self.symbol_frozen),
                **self.percentages()}


def assess_account(*, cash, cash_includes_frozen, frozen_cash, reservations, symbol,
                   position_value, symbol_value):
    """Reservations include fees. Count these as exposure, never additional equity."""
    if type(cash_includes_frozen) is not bool or not isinstance(reservations, dict) or not symbol:
        raise ValueError("账户资金口径或预留明细缺失")
    balance = as_decimal(cash, "现金")
    frozen = as_decimal(frozen_cash, "冻结资金")
    held = as_decimal(position_value, "持仓市值")
    single = as_decimal(symbol_value, "同券市值")
    tolerance = Decimal("0.000001")
    if min(balance, frozen, held, single) < 0 or single > held:
        raise ValueError("账户金额或持仓市值异常")
    amounts = {code: as_decimal(amount, "委托预留") for code, amount in reservations.items()}
    if (any(not code or amount < 0 for code, amount in amounts.items())
            or abs(sum(amounts.values()) - frozen) > tolerance):
        raise ValueError("账户冻结与在途买单不一致")
    if cash_includes_frozen:
        total = balance
        available = balance - frozen
    else:
        # Only recombine SQLite REAL buckets here. Risk arithmetic remains decimal.
        total = as_decimal(fsum((balance, frozen)), "账户资金")
        available = balance
    if available < -tolerance or total + held <= 0:
        raise ValueError("可用现金或账户权益异常")
    return AccountRisk(total + held, max(Decimal(0), available), frozen, held, single,
                       amounts.get(symbol, Decimal(0)))


def v2_exposure(account, symbol, position_value, symbol_value):
    """Missing order reconciliation prevents new exposure without blocking exits."""
    try:
        return assess_account(cash=account.get("cash"), cash_includes_frozen=True,
                              frozen_cash=account.get("frozen_cash"),
                              reservations=account.get("buy_reservations"), symbol=symbol,
                              position_value=position_value, symbol_value=symbol_value).percentages()
    except ValueError:
        return {"single_bond_position_pct": None, "total_position_pct": None}
