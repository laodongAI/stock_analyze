"""Evidence-backed CN exchange calendar resolver for CB5M readiness.

Legacy weekday/holiday helpers and AkShare date-only sets are deliberately not
upgraded to VERIFIED: this port requires a versioned, published calendar
snapshot with explicit session intervals and lunch/auction/closed semantics.
"""
from __future__ import annotations

from datetime import date, datetime, time
from typing import Any, Mapping


class CB5MTradingCalendarResolver:
    def __init__(self, source: Any | None = None) -> None:
        self._source = source

    @staticmethod
    def _parse_time(value: Any, field: str) -> time:
        if not isinstance(value, str):
            raise ValueError(f"CALENDAR_{field}_INVALID")
        try:
            return time.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"CALENDAR_{field}_INVALID") from exc

    def resolve_session(self, *, as_of: datetime) -> dict[str, Any]:
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            return {"status": "UNKNOWN", "reason_code": "CALENDAR_AS_OF_TIMEZONE_MISSING"}
        if self._source is None:
            return {"status": "UNKNOWN", "reason_code": "TRADING_CALENDAR_SOURCE_NOT_CONFIGURED"}
        try:
            snapshot = self._source.fetch_calendar_evidence(as_of=as_of)
            if not isinstance(snapshot, Mapping):
                raise ValueError("CALENDAR_EVIDENCE_SHAPE_INVALID")
            required = ("calendar_version", "evidence_id",
                        "valid_for_date", "trading_day", "is_trading_day", "sessions")
            if any(snapshot.get(key) is None or (isinstance(snapshot.get(key), str) and not snapshot[key].strip()) for key in required):
                raise ValueError("CALENDAR_EVIDENCE_INCOMPLETE")
            local = as_of.astimezone(__import__("zoneinfo").ZoneInfo("Asia/Shanghai"))
            target_date = local.date().isoformat()
            if snapshot.get("published_at"):
                published = datetime.fromisoformat(str(snapshot["published_at"]).replace("Z", "+00:00"))
                if published.tzinfo is None or published.utcoffset() is None:
                    raise ValueError("CALENDAR_PUBLICATION_TIME_INVALID")
                if published.astimezone(local.tzinfo) > local:
                    raise ValueError("CALENDAR_EVIDENCE_PUBLISHED_IN_FUTURE")
            elif snapshot.get("published_date"):
                published_date = date.fromisoformat(str(snapshot["published_date"]))
                if published_date.isoformat() >= target_date:
                    raise ValueError("CALENDAR_PUBLICATION_DATE_TIME_UNRESOLVED")
            else:
                raise ValueError("CALENDAR_PUBLICATION_EVIDENCE_MISSING")
            if str(snapshot["valid_for_date"]) != target_date or str(snapshot["trading_day"]) != target_date:
                raise ValueError("CALENDAR_DATE_MISMATCH")
            if not isinstance(snapshot["is_trading_day"], bool):
                raise ValueError("CALENDAR_TRADING_DAY_FLAG_INVALID")
            if not snapshot["is_trading_day"]:
                return {
                    "status": "VERIFIED", "calendar_version": snapshot["calendar_version"],
                    "evidence_id": snapshot["evidence_id"], "trading_day": target_date,
                    "valid_for_date": target_date, "session_state": "HOLIDAY",
                }
            sessions = snapshot["sessions"]
            if not isinstance(sessions, list) or not sessions:
                raise ValueError("CALENDAR_SESSION_SCHEDULE_MISSING")
            parsed = []
            allowed = {"PRE_OPEN_AUCTION", "MORNING_SESSION", "LUNCH_BREAK",
                       "AFTERNOON_SESSION", "CLOSING_AUCTION", "AFTER_HOURS"}
            for row in sessions:
                if not isinstance(row, Mapping):
                    raise ValueError("CALENDAR_SESSION_ROW_INVALID")
                state = row.get("state")
                if state not in allowed:
                    raise ValueError("CALENDAR_SESSION_STATE_INVALID")
                start = self._parse_time(row.get("start"), "SESSION_START")
                end = self._parse_time(row.get("end"), "SESSION_END")
                if start >= end:
                    raise ValueError("CALENDAR_SESSION_RANGE_INVALID")
                parsed.append((start, end, state))
            states = {item[2] for item in parsed}
            if not {"MORNING_SESSION", "LUNCH_BREAK", "AFTERNOON_SESSION"}.issubset(states):
                raise ValueError("CALENDAR_REQUIRED_SESSION_SEMANTICS_MISSING")
            parsed.sort(key=lambda item: item[0])
            if any(parsed[i][1] > parsed[i + 1][0] for i in range(len(parsed) - 1)):
                raise ValueError("CALENDAR_SESSION_OVERLAP")
            current_time = local.time().replace(tzinfo=None)
            state = next((name for start, end, name in parsed if start <= current_time < end), "CLOSED")
            return {
                "status": "VERIFIED", "calendar_version": str(snapshot["calendar_version"]),
                "evidence_id": str(snapshot["evidence_id"]), "trading_day": target_date,
                "valid_for_date": target_date, "session_state": state,
            }
        except Exception as exc:
            return {"status": "UNKNOWN", "reason_code": str(exc) or "CALENDAR_RESOLUTION_FAILED"}


__all__ = ["CB5MTradingCalendarResolver"]
