"""Immutable point-in-time paper-account state snapshot contract."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import math
from typing import Any, Mapping, Sequence


def _number(value: Any, field: str, *, minimum: float | None = None,
            maximum: float | None = None) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(float(value)):
        raise ValueError(f"{field} must be a finite number")
    result = float(value)
    if minimum is not None and result < minimum:
        raise ValueError(f"{field} must be >= {minimum}")
    if maximum is not None and result > maximum:
        raise ValueError(f"{field} must be <= {maximum}")
    return result


def _aware_datetime(value: Any, field: str) -> datetime:
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return parsed


@dataclass(frozen=True, slots=True)
class AccountPositionSnapshot:
    symbol: str
    quantity: int
    frozen_quantity: int
    average_price: float
    mark_price: float | None
    mark_timestamp: datetime | None
    mark_source: str | None
    mark_source_revision: str | None
    price_basis: str | None
    mark_valid: bool
    unrealized_pnl_gross: float | None


@dataclass(frozen=True, slots=True)
class AccountStateSnapshot:
    account_id: str
    as_of: datetime
    cash: float
    frozen_cash: float
    available_cash: float
    positions: tuple[AccountPositionSnapshot, ...]
    equity: float | None
    gross_exposure: float | None
    unrealized_pnl_gross: float | None
    portfolio_drawdown_pct: float | None
    equity_curve_revision: str | None
    quality_status: str
    missing_fields: tuple[str, ...]
    source_revision: str
    snapshot_id: str
    can_increase_risk: bool


def build_account_state_snapshot(
    account_state: Mapping[str, Any],
    marks: Mapping[str, Mapping[str, Any]],
    *,
    as_of: datetime,
    max_mark_age_seconds: float = 120.0,
    portfolio_drawdown_pct: float | None = None,
    equity_curve_revision: str | None = None,
) -> AccountStateSnapshot:
    """Build an immutable snapshot; missing/stale marks fail closed for new risk.

    PnL is gross against the account's persisted average_price. It is not FIFO
    lot-level realized accounting and excludes fees; drawdown requires a
    separate persisted equity curve; callers must supply its as-of drawdown and revision.
    """
    as_of = _aware_datetime(as_of, "as_of")
    max_age = _number(max_mark_age_seconds, "max_mark_age_seconds", minimum=0)
    account_id = str(account_state.get("account_id") or "").strip()
    if not account_id:
        raise ValueError("account_id is required")
    cash = _number(account_state.get("cash"), "cash", minimum=0)
    frozen_cash = _number(account_state.get("frozen_cash", 0), "frozen_cash", minimum=0)
    if frozen_cash > cash:
        raise ValueError("frozen_cash cannot exceed cash")
    raw_positions = account_state.get("positions") or ()
    if not isinstance(raw_positions, Sequence) or isinstance(raw_positions, (str, bytes)):
        raise ValueError("positions must be a sequence")

    positions: list[AccountPositionSnapshot] = []
    missing: list[str] = []
    market_value = gross_exposure = pnl = 0.0
    all_marks_valid = True
    for raw in sorted(raw_positions, key=lambda item: str(item.get("symbol") or "")):
        symbol = str(raw.get("symbol") or "").strip()
        if not symbol:
            raise ValueError("position symbol is required")
        quantity = raw.get("quantity")
        frozen_quantity = raw.get("frozen_quantity", 0)
        if (not isinstance(quantity, int) or isinstance(quantity, bool) or quantity < 0
                or not isinstance(frozen_quantity, int) or isinstance(frozen_quantity, bool)
                or frozen_quantity < 0 or frozen_quantity > quantity):
            raise ValueError(f"invalid position quantity: {symbol}")
        average_price = _number(raw.get("average_price", 0), f"{symbol}.average_price", minimum=0)
        mark = marks.get(symbol)
        mark_price = mark_timestamp = mark_source = mark_revision = price_basis = None
        valid = False
        position_pnl = None
        if mark is not None:
            try:
                candidate_price = _number(mark.get("price"), f"{symbol}.mark.price", minimum=0.0000001)
                candidate_time = _aware_datetime(mark.get("timestamp"), f"{symbol}.mark.timestamp")
                age = (as_of - candidate_time).total_seconds()
                candidate_source = str(mark.get("source") or "").strip()
                candidate_revision = str(mark.get("source_revision") or "").strip()
                candidate_basis = str(mark.get("price_basis") or "").strip()
                if (0 <= age <= max_age and candidate_source and candidate_revision and candidate_basis):
                    mark_price, mark_timestamp = candidate_price, candidate_time
                    mark_source, mark_revision, price_basis = candidate_source, candidate_revision, candidate_basis
                    valid = True
            except (TypeError, ValueError):
                valid = False
        if valid:
            market_value += quantity * mark_price
            gross_exposure += abs(quantity * mark_price)
            position_pnl = quantity * (mark_price - average_price)
            pnl += position_pnl
        else:
            all_marks_valid = False
            missing.append(f"positions.{symbol}.trusted_mark")
        positions.append(AccountPositionSnapshot(
            symbol, quantity, frozen_quantity, average_price, mark_price,
            mark_timestamp, mark_source, mark_revision, price_basis, valid, position_pnl,
        ))

    equity = cash + market_value if all_marks_valid else None
    exposure = gross_exposure if all_marks_valid else None
    unrealized = pnl if all_marks_valid else None
    drawdown = (
        _number(portfolio_drawdown_pct, "portfolio_drawdown_pct", minimum=0, maximum=100)
        if portfolio_drawdown_pct is not None else None
    )
    curve_revision = str(equity_curve_revision or "").strip() or None
    if drawdown is None:
        missing.append("portfolio_drawdown_pct")
    if curve_revision is None:
        missing.append("equity_curve_revision")
    risk_ready = all_marks_valid and drawdown is not None and curve_revision is not None
    quality = "valid" if risk_ready else "degraded" if not all_marks_valid else "partial"
    payload = {
        "account_id": account_id, "as_of": as_of.isoformat(),
        "cash": cash, "frozen_cash": frozen_cash,
        "positions": [{
            "symbol": item.symbol, "quantity": item.quantity,
            "frozen_quantity": item.frozen_quantity, "average_price": item.average_price,
            "mark_price": item.mark_price,
            "mark_timestamp": item.mark_timestamp.isoformat() if item.mark_timestamp else None,
            "mark_source": item.mark_source, "mark_source_revision": item.mark_source_revision,
            "price_basis": item.price_basis, "mark_valid": item.mark_valid,
        } for item in positions],
        "ledger_event_count": account_state.get("ledger_event_count"),
        "portfolio_drawdown_pct": drawdown,
        "equity_curve_revision": curve_revision,
        "quality_status": quality, "missing_fields": sorted(missing),
    }
    fingerprint = hashlib.sha256(json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode()).hexdigest()
    return AccountStateSnapshot(
        account_id, as_of, cash, frozen_cash, cash - frozen_cash,
        tuple(positions), equity, exposure, unrealized, drawdown, curve_revision, quality,
        tuple(sorted(missing)), fingerprint, fingerprint, risk_ready,
    )


__all__ = [
    "AccountPositionSnapshot", "AccountStateSnapshot",
    "build_account_state_snapshot",
]
