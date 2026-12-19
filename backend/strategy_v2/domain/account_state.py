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
class AccountLotSnapshot:
    lot_id: str
    source_fill_id: str
    opened_at: datetime
    execution_sequence: int
    original_quantity: int
    remaining_quantity: int
    unit_cost: float
    remaining_cost: float
    mark_price: float | None
    market_value: float | None
    unrealized_pnl_after_entry_fee_before_exit_fee: float | None
    holding_seconds: float
    holding_calendar_days: float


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
    fifo_lots: tuple[AccountLotSnapshot, ...]
    unrealized_pnl_fifo_after_entry_fee_before_exit_fee: float | None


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
    unrealized_pnl_fifo_after_entry_fee_before_exit_fee: float | None
    fifo_lot_count: int
    fifo_lot_reconciliation_status: str
    portfolio_drawdown_pct: float | None
    equity_curve_revision: str | None
    quality_status: str
    missing_fields: tuple[str, ...]
    source_revision: str
    snapshot_id: str
    can_increase_risk: bool


def _validated_lot(raw_lot: Mapping[str, Any], symbol: str, as_of: datetime):
    lot_id = str(raw_lot.get("lot_id") or "").strip()
    source_fill_id = str(raw_lot.get("source_fill_id") or "").strip()
    opened_at = _aware_datetime(raw_lot.get("opened_at"), f"{symbol}.lot.opened_at")
    sequence = raw_lot.get("execution_sequence")
    original_quantity = raw_lot.get("original_quantity")
    remaining_quantity = raw_lot.get("remaining_quantity")
    unit_cost = _number(raw_lot.get("unit_cost"), f"{symbol}.lot.unit_cost", minimum=0)
    if (not lot_id or not source_fill_id or not isinstance(sequence, int) or isinstance(sequence, bool)
            or sequence < 0 or not isinstance(original_quantity, int) or isinstance(original_quantity, bool)
            or original_quantity <= 0 or not isinstance(remaining_quantity, int)
            or isinstance(remaining_quantity, bool) or remaining_quantity < 0
            or remaining_quantity > original_quantity):
        raise ValueError("invalid FIFO lot identity or quantity")
    holding_seconds = (as_of - opened_at).total_seconds()
    if holding_seconds < 0:
        raise ValueError("FIFO lot opened after account snapshot as_of")
    return (lot_id, source_fill_id, opened_at, sequence, original_quantity,
            remaining_quantity, unit_cost, holding_seconds)


def build_account_state_snapshot(
    account_state: Mapping[str, Any],
    marks: Mapping[str, Mapping[str, Any]],
    *,
    as_of: datetime,
    max_mark_age_seconds: float = 120.0,
    portfolio_drawdown_pct: float | None = None,
    equity_curve_revision: str | None = None,
    fifo_lots: Sequence[Mapping[str, Any]] | None = None,
) -> AccountStateSnapshot:
    """Build an immutable snapshot; missing/stale marks fail closed for new risk.

    Average-cost PnL remains available for compatibility. FIFO unrealized PnL is
    calculated per open lot using its entry unit_cost (which includes entry fees),
    before any hypothetical exit fee. Every non-zero position must reconcile to
    the supplied immutable FIFO lots before the snapshot can authorize new risk.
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
    market_value = gross_exposure = pnl = fifo_pnl = 0.0
    all_marks_valid = True
    fifo_complete = True
    raw_lots_by_symbol: dict[str, list[Mapping[str, Any]]] = {}
    if fifo_lots is not None:
        if not isinstance(fifo_lots, Sequence) or isinstance(fifo_lots, (str, bytes)):
            raise ValueError("fifo_lots must be a sequence")
        seen_lot_ids: set[str] = set()
        for raw_lot in fifo_lots:
            if not isinstance(raw_lot, Mapping):
                fifo_complete = False
                missing.append("fifo_lots.invalid_row")
                continue
            symbol_key = str(raw_lot.get("symbol") or "").strip()
            lot_key = str(raw_lot.get("lot_id") or "").strip()
            if not symbol_key or not lot_key or lot_key in seen_lot_ids:
                fifo_complete = False
                missing.append("fifo_lots.invalid_or_duplicate_identity")
                continue
            seen_lot_ids.add(lot_key)
            raw_lots_by_symbol.setdefault(symbol_key, []).append(raw_lot)
    elif any(int(item.get("quantity", 0) or 0) > 0 for item in raw_positions):
        fifo_complete = False
        missing.append("fifo_lots")
    position_symbols = {str(item.get("symbol") or "").strip() for item in raw_positions}
    orphan_symbols = sorted(set(raw_lots_by_symbol) - position_symbols)
    # The ledger retains closed lots after a position disappears.
    for symbol in orphan_symbols:
        try:
            for lot in raw_lots_by_symbol[symbol]:
                _validated_lot(lot, symbol, as_of)
                if lot["remaining_quantity"] != 0:
                    fifo_complete = False
                    missing.append(f"fifo_lots.orphan_position:{symbol}")
                    break
        except (TypeError, ValueError):
            fifo_complete = False
            missing.append(f"positions.{symbol}.fifo_lot_invalid")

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
        position_pnl = None
        position_fifo_pnl = 0.0
        lot_snapshots: list[AccountLotSnapshot] = []
        lot_quantity = 0
        lot_rows = raw_lots_by_symbol.get(symbol, [])
        for raw_lot in sorted(lot_rows, key=lambda item: (
            item.get("execution_sequence", 0), str(item.get("opened_at", "")),
            str(item.get("lot_id", "")),
        )):
            try:
                (lot_id, source_fill_id, opened_at, sequence, original_quantity,
                 remaining_quantity, unit_cost, holding_seconds) = _validated_lot(raw_lot, symbol, as_of)
                if remaining_quantity == 0:
                    continue
                lot_quantity += remaining_quantity
                lot_market_value = remaining_quantity * mark_price if valid else None
                lot_unrealized = remaining_quantity * (mark_price - unit_cost) if valid else None
                if lot_unrealized is not None:
                    position_fifo_pnl += lot_unrealized
                lot_snapshots.append(AccountLotSnapshot(
                    lot_id, source_fill_id, opened_at, sequence, original_quantity,
                    remaining_quantity, unit_cost, remaining_quantity * unit_cost,
                    mark_price if valid else None, lot_market_value, lot_unrealized,
                    holding_seconds, holding_seconds / 86400.0,
                ))
            except (TypeError, ValueError, OverflowError):
                fifo_complete = False
                missing.append(f"positions.{symbol}.fifo_lot_invalid")
        if lot_quantity != quantity:
            fifo_complete = False
            missing.append(f"positions.{symbol}.fifo_quantity_reconciliation")
        if valid and lot_quantity == quantity:
            fifo_pnl += position_fifo_pnl
        else:
            position_fifo_pnl = None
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
            tuple(lot_snapshots), position_fifo_pnl,
        ))

    equity = cash + market_value if all_marks_valid else None
    exposure = gross_exposure if all_marks_valid else None
    unrealized = pnl if all_marks_valid else None
    fifo_unrealized = fifo_pnl if all_marks_valid and fifo_complete else None
    if not fifo_complete:
        missing.append("fifo_lot_reconciliation")
    drawdown = (
        _number(portfolio_drawdown_pct, "portfolio_drawdown_pct", minimum=0, maximum=100)
        if portfolio_drawdown_pct is not None else None
    )
    curve_revision = str(equity_curve_revision or "").strip() or None
    if drawdown is None:
        missing.append("portfolio_drawdown_pct")
    if curve_revision is None:
        missing.append("equity_curve_revision")
    risk_ready = all_marks_valid and fifo_complete and drawdown is not None and curve_revision is not None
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
        "fifo_lots": [{
            "lot_id": lot.lot_id, "source_fill_id": lot.source_fill_id,
            "opened_at": lot.opened_at.isoformat(), "execution_sequence": lot.execution_sequence,
            "original_quantity": lot.original_quantity, "remaining_quantity": lot.remaining_quantity,
            "unit_cost": lot.unit_cost, "remaining_cost": lot.remaining_cost,
            "mark_price": lot.mark_price, "market_value": lot.market_value,
            "unrealized_pnl_after_entry_fee_before_exit_fee": lot.unrealized_pnl_after_entry_fee_before_exit_fee,
            "holding_seconds": lot.holding_seconds,
        } for position in positions for lot in position.fifo_lots],
        "fifo_lot_reconciliation_status": "balanced" if fifo_complete else "not_reconciled",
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
        tuple(positions), equity, exposure, unrealized, fifo_unrealized,
        sum(len(item.fifo_lots) for item in positions),
        "balanced" if fifo_complete else "not_reconciled",
        drawdown, curve_revision, quality,
        tuple(sorted(missing)), fingerprint, fingerprint, risk_ready,
    )


__all__ = [
    "AccountLotSnapshot", "AccountPositionSnapshot", "AccountStateSnapshot",
    "build_account_state_snapshot",
]
