"""File-backed official calendar evidence for CB5M.

Only the explicit 2026 SSE/SZSE annual holiday notices and exchange-specific
convertible-bond session rules are represented. Unknown years fail closed.
This adapter is not wired into production Composition Root automatically.
"""
from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any


class OfficialCB5MCalendarFileAdapter:
    def __init__(self, evidence_path: str | Path, *, exchange: str) -> None:
        exchange = str(exchange).upper()
        if exchange not in {"SSE", "SZSE"}:
            raise ValueError("CALENDAR_EXCHANGE_UNSUPPORTED")
        self._path = Path(evidence_path)
        self._exchange = exchange

    def fetch_calendar_evidence(self, *, as_of: datetime) -> dict[str, Any]:
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("CALENDAR_AS_OF_TIMEZONE_MISSING")
        from zoneinfo import ZoneInfo
        target = as_of.astimezone(ZoneInfo("Asia/Shanghai")).date()
        document = json.loads(self._path.read_text(encoding="utf-8"))
        if document.get("schema_version") != 1:
            raise ValueError("CALENDAR_FILE_SCHEMA_UNSUPPORTED")
        if document.get("interim_closure_audit_status") != "COMPLETE":
            raise ValueError("CALENDAR_INTERIM_NOTICE_AUDIT_INCOMPLETE")
        start = date.fromisoformat(document["supported_from"])
        end = date.fromisoformat(document["supported_to"])
        if target < start or target > end:
            raise ValueError("CALENDAR_EVIDENCE_DATE_NOT_COVERED")
        holiday = any(
            date.fromisoformat(left) <= target <= date.fromisoformat(right)
            for left, right in document["holiday_ranges"]
        )
        trading_day = target.weekday() < 5 and not holiday
        rule = document["session_rule_evidence"].get(self._exchange)
        if not isinstance(rule, dict) or not rule.get("sessions"):
            raise ValueError("CALENDAR_EXCHANGE_SESSION_EVIDENCE_MISSING")
        annual = next(
            (item for item in document["annual_schedule_evidence"]
             if item.get("exchange") == self._exchange), None,
        )
        if annual is None:
            raise ValueError("CALENDAR_ANNUAL_NOTICE_MISSING")
        return {
            "calendar_version": document["calendar_version"],
            "evidence_id": f'{annual["document_id"]}|{rule["document_id"]}',
            "published_at": document.get("published_at"),
            "published_date": document.get("published_date"),
            "valid_for_date": target.isoformat(),
            "trading_day": target.isoformat(),
            "is_trading_day": trading_day,
            "sessions": rule["sessions"],
            "exchange": self._exchange,
            "annual_notice_url": annual["url"],
            "session_rule_url": rule["url"],
        }


__all__ = ["OfficialCB5MCalendarFileAdapter"]
