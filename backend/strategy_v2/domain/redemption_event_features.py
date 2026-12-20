"""Point-in-time redemption event phase and countdown semantics."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Callable, Mapping


_ACTIVE = {"announced", "已触发", "in_progress", "triggered", "实施", "待赎回", "强赎"}
_CANCELLED = {"已撤销", "终止", "cancelled", "canceled"}


def _event_date(value: Any) -> date | None:
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _signed_trading_days(start: date, end: date,
                         is_trading_day: Callable[[date], bool]) -> int:
    if end == start:
        return 0
    direction = 1 if end > start else -1
    cursor = start + timedelta(days=direction)
    count = 0
    while cursor <= end if direction > 0 else cursor >= end:
        if is_trading_day(cursor):
            count += 1
        cursor += timedelta(days=direction)
    return count * direction


def build_redemption_event_features(
    event: Mapping[str, Any] | None,
    as_of_date: date,
    *,
    is_trading_day: Callable[[date], bool] | None = None,
) -> dict[str, Any]:
    """Build features only from the latest event version already observed at as_of.

    Trading-day values deliberately remain UNKNOWN without a complete injected
    exchange calendar; a weekday-only fallback is unsafe for historical replay.
    """
    values = {
        "redeem_days_to_last_trade_calendar": None,
        "redeem_days_to_redemption_calendar": None,
        "redeem_days_to_last_trade_trading": None,
        "redeem_days_to_redemption_trading": None,
    }
    validity = {key: False for key in values}
    if event is None:
        return {"values": values, "validity": validity,
                "stage": "unknown", "stage_valid": False}

    last_trade = _event_date(event.get("last_trade_date"))
    redemption = _event_date(event.get("redemption_date"))
    effective = _event_date(event.get("effective_date"))
    announced = _event_date(event.get("announced_date"))
    for key, target in (
        ("redeem_days_to_last_trade_calendar", last_trade),
        ("redeem_days_to_redemption_calendar", redemption),
    ):
        if target is not None:
            values[key] = (target - as_of_date).days
            validity[key] = True
    if is_trading_day is not None:
        for key, target in (
            ("redeem_days_to_last_trade_trading", last_trade),
            ("redeem_days_to_redemption_trading", redemption),
        ):
            if target is not None:
                values[key] = _signed_trading_days(as_of_date, target, is_trading_day)
                validity[key] = True

    status = str(event.get("event_status") or "").strip().casefold()
    if status in {item.casefold() for item in _CANCELLED}:
        stage = "cancelled"
    elif status in {"未触发", "none", "no_event"}:
        stage = "not_triggered"
    elif status in {item.casefold() for item in _ACTIVE}:
        if redemption is not None and as_of_date > redemption:
            stage = "completed"
        elif effective is not None and as_of_date >= effective:
            stage = "execution_window"
        elif last_trade is not None and as_of_date > last_trade:
            stage = "last_trade_passed"
        elif announced is not None:
            stage = "announced"
        elif status in {"已触发", "triggered"}:
            stage = "triggered"
        else:
            stage = "processing"
    else:
        stage = "unknown"
    return {"values": values, "validity": validity,
            "stage": stage, "stage_valid": stage != "unknown"}


__all__ = ["build_redemption_event_features"]
