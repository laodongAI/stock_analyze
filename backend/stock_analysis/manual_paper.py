# -*- coding: utf-8 -*-
"""独立手动模拟账户的委托、冻结资金和本地Bar撮合。"""
from __future__ import annotations
import uuid
from datetime import datetime, timezone
import pandas as pd

from . import store
from .fusion_live import ensure_schema, _finite
from .config import BOND_COST
from infrastructure.repositories.manual_paper_ledger import ManualPaperLedgerRepository


def _aware(value):
    stamp = pd.Timestamp(value)
    return stamp.tz_localize("Asia/Shanghai") if stamp.tzinfo is None else stamp


def list_orders(account_id: str | None = None, limit: int = 200) -> dict:
    """Compatibility entry point for Repository-backed manual order queries."""
    return ManualPaperLedgerRepository.list_orders(account_id, limit)


def create_order(account_id: str, code: str, side: str, limit_price: float,
                 quantity: int, signal_at: str, expires_at: str, reason: str = "",
                 stop_price: float | None = None) -> dict:
    """Compatibility entry point for the atomic Infrastructure order reservation."""
    return ManualPaperLedgerRepository.create_order(
        account_id, code, side, limit_price, quantity, signal_at, expires_at,
        reason, stop_price,
    )


def cancel_order(order_id: str) -> dict:
    """Compatibility entry point for Repository-backed cancel and cash release."""
    return ManualPaperLedgerRepository.cancel_order(order_id)


def match_pending(account_id: str | None = None, period: str = "15",
                  max_participation: float = 0.05) -> dict:
    """Compatibility entry point for Repository-backed manual paper Bar matching."""
    return ManualPaperLedgerRepository.match_pending(account_id, period, max_participation)


def list_fills(account_id: str | None = None, limit: int = 200) -> dict:
    """Compatibility entry point for Repository-backed manual fill queries."""
    return ManualPaperLedgerRepository.list_fills(account_id, limit)


# Private compatibility aliases retained for older tests and integrations.
_buy_risk_assessment = ManualPaperLedgerRepository._buy_risk_assessment
_match_stop_losses = ManualPaperLedgerRepository._match_stop_losses
