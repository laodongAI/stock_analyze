# -*- coding: utf-8 -*-
"""Legacy facade for manual-paper order and fill queries; matching lives in Application."""
from __future__ import annotations

# Retained as module attributes for legacy integrations that patch the V1 market/config modules.
from . import store
from .config import BOND_COST
from infrastructure.repositories.manual_paper_ledger import ManualPaperLedgerRepository


def list_orders(account_id: str | None = None, limit: int = 200) -> dict:
    """Compatibility entry point for Repository-backed manual order queries."""
    return ManualPaperLedgerRepository().list_orders(account_id, limit)


def create_order(account_id: str, code: str, side: str, limit_price: float,
                 quantity: int, signal_at: str, expires_at: str, reason: str = "",
                 stop_price: float | None = None) -> dict:
    """Compatibility entry point for the atomic Infrastructure order reservation."""
    return ManualPaperLedgerRepository().create_order(
        account_id, code, side, limit_price, quantity, signal_at, expires_at,
        reason, stop_price,
    )


def cancel_order(order_id: str) -> dict:
    """Compatibility entry point for Repository-backed cancel and cash release."""
    return ManualPaperLedgerRepository().cancel_order(order_id)


def list_fills(account_id: str | None = None, limit: int = 200) -> dict:
    """Compatibility entry point for Repository-backed manual fill queries."""
    return ManualPaperLedgerRepository().list_fills(account_id, limit)


# Private compatibility aliases retained for older tests and integrations.
def _buy_risk_assessment(conn, account_id, limit_price, stop_price, quantity):
    return ManualPaperLedgerRepository()._buy_risk_assessment(
        conn, account_id, limit_price, stop_price, quantity,
    )
