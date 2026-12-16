"""Accounting calculations for the legacy Fusion Paper weighted-average contract.

This module contains pure calculations only. It deliberately does not implement FIFO:
historical Fusion Paper positions persist one aggregate entry price and fee balance.
"""
from __future__ import annotations


def weighted_average_buy_fill(
    current_entry_price: float,
    current_quantity: int,
    added_effective_price: float,
    added_quantity: int,
) -> float:
    """Return the same quantity-weighted entry price used by V1 Fusion Paper."""
    current_quantity = int(current_quantity)
    added_quantity = int(added_quantity)
    if current_quantity < 0 or added_quantity <= 0:
        raise ValueError("买入持仓数量必须有效")
    total_quantity = current_quantity + added_quantity
    if total_quantity <= 0:
        raise ValueError("买入后持仓数量必须为正数")
    if current_quantity == 0:
        return float(added_effective_price)
    return (
        float(current_entry_price) * current_quantity
        + float(added_effective_price) * added_quantity
    ) / total_quantity


def allocate_weighted_average_sell_fill(
    entry_price: float,
    open_quantity: int,
    remaining_entry_fee: float,
    sell_quantity: int,
    effective_exit_price: float,
    exit_fee: float,
) -> tuple[float, float, int, float]:
    """Allocate aggregate entry fees pro rata and calculate this sell fill's PnL.

    Returns (allocated_entry_fee, realized_pnl, remaining_quantity,
    remaining_entry_fee). The proportional allocation intentionally preserves
    the existing V1/V2 Fusion Paper aggregate weighted-average behavior.
    """
    open_quantity = int(open_quantity)
    sell_quantity = int(sell_quantity)
    if open_quantity <= 0 or sell_quantity <= 0 or sell_quantity > open_quantity:
        raise ValueError("卖出数量必须在当前持仓数量范围内")
    fee_balance = float(remaining_entry_fee)
    allocated_entry_fee = fee_balance * sell_quantity / open_quantity
    realized_pnl = (
        (float(effective_exit_price) - float(entry_price)) * sell_quantity
        - allocated_entry_fee
        - float(exit_fee)
    )
    return (
        allocated_entry_fee,
        realized_pnl,
        open_quantity - sell_quantity,
        fee_balance - allocated_entry_fee,
    )
