"""Conservative adapter for EastMoney broker deal rows.

Broker OCR rows are evidence candidates, not V2 ledger fills. A row becomes
accounting-eligible only when its broker deal/order identifiers, timezone,
exact V2 order mapping, and fee evidence are all present. Missing provenance
is retained as a blocker rather than guessed.
"""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
import math
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class EastMoneyDealMappingError(ValueError):
    """The supplied broker deal evidence cannot be safely normalized."""


_SIDE_MAP = {
    "BUY": "BUY",
    "SELL": "SELL",
    "买入": "BUY",
    "证券买入": "BUY",
    "卖出": "SELL",
    "证券卖出": "SELL",
}


def _finite_number(value: Any, field: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EastMoneyDealMappingError(f"{field} must be a numeric broker field")
    number = float(value)
    if not math.isfinite(number) or (positive and number <= 0):
        raise EastMoneyDealMappingError(f"{field} must be finite and positive")
    return number


def _quantity(value: Any) -> int:
    if isinstance(value, bool):
        raise EastMoneyDealMappingError("quantity must be a positive integer")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise EastMoneyDealMappingError("quantity must be a positive integer") from exc
    if not math.isfinite(number) or number <= 0 or not number.is_integer():
        raise EastMoneyDealMappingError("quantity must be a positive integer")
    return int(number)


def normalize_eastmoney_deals(
    rows: Sequence[Mapping[str, Any]],
    *,
    account_id: str,
    timezone_name: str,
    order_mapping: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Normalize broker deals while preserving gaps in external provenance.

    order_mapping is keyed by exact broker order_no and must provide
    run_id/snapshot_id/timeframe/strategy_version for the V2 run that created
    that broker order. No symbol/time proximity matching is attempted.
    """
    if not isinstance(account_id, str) or not account_id.strip():
        raise EastMoneyDealMappingError("account_id is required")
    if not isinstance(order_mapping, Mapping):
        raise EastMoneyDealMappingError("order_mapping must be an object")
    if not isinstance(timezone_name, str) or not timezone_name.strip():
        raise EastMoneyDealMappingError("an explicit valid IANA timezone is required")
    try:
        zone = ZoneInfo(timezone_name.strip())
    except (TypeError, ValueError, ZoneInfoNotFoundError) as exc:
        raise EastMoneyDealMappingError("an explicit valid IANA timezone is required") from exc

    candidates: list[dict[str, Any]] = []
    seen_deals: set[str] = set()
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise EastMoneyDealMappingError(f"deal row {index} must be an object")
        deal_no = str(row.get("deal_no") or "").strip()
        if not deal_no:
            raise EastMoneyDealMappingError(f"deal row {index} is missing broker deal_no")
        trade_date = str(row.get("trade_date") or "").strip()
        deal_identity = f"{trade_date}|{deal_no}"
        if deal_identity in seen_deals:
            raise EastMoneyDealMappingError(f"duplicate broker deal_no: {deal_identity}")
        seen_deals.add(deal_identity)

        order_no = str(row.get("order_no") or "").strip()
        code = str(row.get("code") or "").strip()
        if not code:
            raise EastMoneyDealMappingError(f"deal {deal_no} is missing security code")
        raw_side = str(row.get("side") or "").strip().upper()
        side = _SIDE_MAP.get(raw_side) or _SIDE_MAP.get(str(row.get("side") or "").strip())
        if side is None:
            raise EastMoneyDealMappingError(f"deal {deal_no} has an unknown side")
        quantity = _quantity(row.get("num"))
        price = _finite_number(row.get("price"), "price", positive=True)

        clock = str(row.get("ts") or "").strip()
        try:
            naive = datetime.fromisoformat(f"{trade_date}T{clock}")
        except ValueError as exc:
            raise EastMoneyDealMappingError(
                f"deal {deal_no} requires ISO trade_date and time"
            ) from exc
        if naive.tzinfo is not None:
            raise EastMoneyDealMappingError(
                f"deal {deal_no} timestamp must be local wall time; timezone comes from timezone_name"
            )
        timestamp = naive.replace(tzinfo=zone).isoformat()

        mapping = order_mapping.get(order_no) if order_no else None
        mapping = mapping if isinstance(mapping, Mapping) else {}
        required = ("run_id", "snapshot_id", "timeframe", "strategy_version", "v2_account_id", "v2_order_id")
        mapped = all(isinstance(mapping.get(key), str) and mapping[key].strip() for key in required)
        gross = row.get("amount")
        if gross is not None:
            gross = _finite_number(gross, "amount")
            if gross < 0:
                raise EastMoneyDealMappingError("amount must be non-negative")
        fee_value = row.get("fee")
        fee = _finite_number(fee_value, "fee") if fee_value is not None else None
        if fee is not None and fee < 0:
            raise EastMoneyDealMappingError("fee must be non-negative")
        blockers = []
        if not order_no:
            blockers.append("MISSING_BROKER_ORDER_NO")
        if not mapped:
            blockers.append("UNMAPPED_V2_ORDER")
        if fee is None:
            blockers.append("MISSING_VERIFIED_FEE")
        identity = sha256(f"{account_id}|{trade_date}|{deal_no}".encode("utf-8")).hexdigest()
        candidates.append({
            "external_source": "eastmoney",
            "external_account_id": account_id,
            "external_deal_id": deal_no,
            "trade_date": trade_date,
            "external_order_id": order_no or None,
            "v2_account_id": mapping.get("v2_account_id") if mapped else None,
            "v2_order_id": mapping.get("v2_order_id") if mapped else None,
            "fill_id": f"em:{identity[:32]}",
            "symbol": code,
            "side": side,
            "timestamp": timestamp,
            "quantity": quantity,
            "price": price,
            "gross_amount": gross,
            "fee": fee,
            "run_id": mapping.get("run_id") if mapped else None,
            "snapshot_id": mapping.get("snapshot_id") if mapped else None,
            "timeframe": mapping.get("timeframe") if mapped else None,
            "strategy_version": mapping.get("strategy_version") if mapped else None,
            "accounting_eligible": not blockers,
            "blockers": blockers,
        })

    return {
        "source": "eastmoney",
        "account_id": account_id,
        "timezone": timezone_name,
        "candidate_count": len(candidates),
        "accounting_eligible_count": sum(item["accounting_eligible"] for item in candidates),
        "blocked_count": sum(not item["accounting_eligible"] for item in candidates),
        "candidates": candidates,
        "limitations": [
            "broker deal rows are not V2 paper ledger events and are never inserted into paper_fills",
            "only exact broker order_no to V2 run mapping is accepted; no symbol/time heuristic matching",
            "fees must be supplied by verified broker evidence or a separately approved fee schedule",
            "unknown strategy/run/snapshot/timezone provenance is not inferred",
        ],
    }
