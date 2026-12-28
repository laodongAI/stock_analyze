from datetime import datetime, timezone

from backend.strategy_v2.application.cb5m_trading_calendar_resolver import CB5MTradingCalendarResolver
from backend.strategy_v2.application.cb5m_bond_underlying_resolver import CB5MBondUnderlyingResolver


AS_OF = datetime(2026, 12, 28, 2, 0, tzinfo=timezone.utc)


class CalendarSource:
    def fetch_calendar_evidence(self, *, as_of):
        return {
            "calendar_version": "exchange-calendar-2026.12",
            "evidence_id": "official-calendar-batch-001",
            "published_at": "2026-12-27T08:00:00+08:00",
            "valid_for_date": "2026-12-28",
            "trading_day": "2026-12-28",
            "is_trading_day": True,
            "sessions": [
                {"start": "09:15", "end": "09:25", "state": "PRE_OPEN_AUCTION"},
                {"start": "09:30", "end": "11:30", "state": "MORNING_SESSION"},
                {"start": "11:30", "end": "13:00", "state": "LUNCH_BREAK"},
                {"start": "13:00", "end": "14:57", "state": "AFTERNOON_SESSION"},
                {"start": "14:57", "end": "15:00", "state": "CLOSING_AUCTION"},
                {"start": "15:00", "end": "23:59", "state": "AFTER_HOURS"},
            ],
        }


def test_calendar_requires_explicit_evidence_and_session_schedule():
    result = CB5MTradingCalendarResolver().resolve_session(as_of=AS_OF)
    assert result["status"] == "UNKNOWN"
    assert result["reason_code"] == "TRADING_CALENDAR_SOURCE_NOT_CONFIGURED"


def test_calendar_classifies_morning_lunch_and_closing_auction():
    resolver = CB5MTradingCalendarResolver(CalendarSource())
    morning = resolver.resolve_session(as_of=AS_OF)
    lunch = resolver.resolve_session(as_of=AS_OF.replace(hour=4, minute=0))
    closing = resolver.resolve_session(as_of=AS_OF.replace(hour=6, minute=58))
    assert morning["session_state"] == "MORNING_SESSION"
    assert lunch["session_state"] == "LUNCH_BREAK"
    assert closing["session_state"] == "CLOSING_AUCTION"
    assert all(item["status"] == "VERIFIED" for item in (morning, lunch, closing))


def test_calendar_rejects_date_only_or_unversioned_evidence():
    class WeakSource:
        def fetch_calendar_evidence(self, *, as_of):
            return {"trading_dates": ["2026-12-28"]}
    result = CB5MTradingCalendarResolver(WeakSource()).resolve_session(as_of=AS_OF)
    assert result["status"] == "UNKNOWN"
    assert result["reason_code"] == "CALENDAR_EVIDENCE_INCOMPLETE"


def test_mapping_does_not_accept_missing_history_source():
    result = CB5MBondUnderlyingResolver().resolve_underlying(bond_code="123456", as_of=AS_OF)
    assert result["status"] == "UNKNOWN"
    assert result["reason_code"] == "BOND_MAPPING_HISTORY_SOURCE_NOT_CONFIGURED"


def test_mapping_requires_pit_validity_and_provenance():
    class History:
        def get_history(self, *, bond_code):
            return [{
                "bond_code": bond_code, "underlying_code": "600000",
                "valid_from": "2026-01-01", "valid_to": None,
                "recorded_at": "2025-12-31T10:00:00+08:00",
                "source_id": "exchange-disclosure", "source_version": "feed-v3",
                "mapping_id": "mapping-row-9", "change_id": "change-9",
            }]
    result = CB5MBondUnderlyingResolver(History()).resolve_underlying(
        bond_code="123456", as_of=AS_OF,
    )
    assert result["status"] == "VERIFIED"
    assert result["underlying_code"] == "600000"
    assert result["change_id"] == "change-9"


def test_mapping_rejects_static_cache_shape_and_expired_mapping():
    class StaticCache:
        def get_history(self, *, bond_code):
            return [{
                "bond_code": bond_code, "underlying_code": "600000",
                "bond_name": "甲转债",
            }]
    result = CB5MBondUnderlyingResolver(StaticCache()).resolve_underlying(
        bond_code="123456", as_of=AS_OF,
    )
    assert result["status"] == "UNKNOWN"
    assert result["reason_code"] == "BOND_MAPPING_PROVENANCE_INCOMPLETE"

    class ExpiredHistory:
        def get_history(self, *, bond_code):
            return [{
                "bond_code": bond_code, "underlying_code": "600000",
                "valid_from": "2025-01-01", "valid_to": "2026-01-01",
                "recorded_at": "2024-12-31T10:00:00+08:00",
                "source_id": "exchange-disclosure", "source_version": "feed-v1",
                "mapping_id": "mapping-old", "change_id": "change-old",
            }]
    expired = CB5MBondUnderlyingResolver(ExpiredHistory()).resolve_underlying(
        bond_code="123456", as_of=AS_OF,
    )
    assert expired["status"] == "UNKNOWN"
    assert expired["reason_code"] == "BOND_MAPPING_NOT_VALID_AT_AS_OF"


def test_mapping_reuses_v1_observed_history_as_partial_not_verified():
    class ObservedHistory:
        def get_history(self, *, bond_code):
            return [{
                "bond_code": bond_code,
                "underlying_code": "600000",
                "observed_at": "2026-12-27T10:00:00+08:00",
                "source_id": "eastmoney_profile_sync",
                "mapping_fingerprint": "sha256:profile-snapshot",
                "change_fields": ["stock_code"],
                "temporal_quality": "OBSERVED_AT_ONLY",
            }]

    result = CB5MBondUnderlyingResolver(ObservedHistory()).resolve_underlying(
        bond_code="123456", as_of=AS_OF,
    )
    assert result["status"] == "PARTIAL"
    assert result["reason_code"] == "BOND_MAPPING_VALID_TIME_NOT_ESTABLISHED"
    assert result["observed_underlying_code"] == "600000"
    assert result["temporal_quality"] == "OBSERVED_AT_ONLY"


def test_v1_profile_mapping_history_adapter_reads_observed_rows_read_only(tmp_path):
    import json
    import sqlite3

    from backend.strategy_v2.infrastructure.v1_bond_profile_mapping_history import (
        V1BondProfileMappingHistoryAdapter,
    )

    db_path = tmp_path / "market.db"
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """CREATE TABLE bond_profile_history(
                id INTEGER PRIMARY KEY, code TEXT, observed_at TEXT, source TEXT,
                profile_json TEXT, change_fields_json TEXT, fingerprint TEXT
            )"""
        )
        connection.execute(
            """INSERT INTO bond_profile_history
               (code, observed_at, source, profile_json, change_fields_json, fingerprint)
               VALUES(?,?,?,?,?,?)""",
            ("123456", "2026-12-27 10:00:00", "eastmoney_profile_sync",
             json.dumps({"stock_code": "600000"}), json.dumps(["stock_code"]), "fp-1"),
        )

    adapter = V1BondProfileMappingHistoryAdapter(str(db_path))
    rows = adapter.get_history(bond_code="123456")
    assert rows[0]["underlying_code"] == "600000"
    assert rows[0]["temporal_quality"] == "OBSERVED_AT_ONLY_TIMEZONE_UNKNOWN"
    with sqlite3.connect(db_path) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM bond_profile_history"
        ).fetchone()[0] == 1



def test_mapping_universe_snapshot_adapter_cross_checks_profile_history(tmp_path):
    import json
    import sqlite3
    from backend.strategy_v2.infrastructure.v1_bond_profile_mapping_history import (
        V1BondUniverseSnapshotMappingHistoryAdapter,
    )

    db_path = tmp_path / "market.db"
    with sqlite3.connect(db_path) as connection:
        connection.execute("""CREATE TABLE bond_profile_history(
            id INTEGER PRIMARY KEY, code TEXT, observed_at TEXT, source TEXT,
            profile_json TEXT, change_fields_json TEXT, fingerprint TEXT
        )""")
        connection.execute("""CREATE TABLE universe_snapshot_history(
            snapshot_date TEXT PRIMARY KEY, snapshot_id TEXT, captured_at TEXT,
            member_count INTEGER, content_sha256 TEXT, schema_version INTEGER
        )""")
        connection.execute("""CREATE TABLE universe_member_snapshot(
            snapshot_date TEXT, code TEXT, name TEXT, stock_code TEXT,
            stock_name TEXT, industry TEXT, convert_price REAL, observed_at TEXT
        )""")
        connection.execute(
            "INSERT INTO bond_profile_history VALUES(1,?,?,?,?,?,?)",
            ("123456", "2026-12-27T10:00:00+08:00", "eastmoney_profile_sync",
             json.dumps({"stock_code": "600000"}), '["stock_code"]', "fp-1"),
        )
        connection.execute(
            "INSERT INTO universe_snapshot_history VALUES(?,?,?,?,?,1)",
            ("2026-12-27", "snapshot-1", "2026-12-27T10:00:00+08:00", 1, "sha-1"),
        )
        connection.execute(
            "INSERT INTO universe_member_snapshot VALUES(?,?,?,?,?,?,?,?)",
            ("2026-12-27", "123456", "甲转债", "000001", "平安银行",
             "银行", 100.0, "2026-12-27T10:00:00+08:00"),
        )

    adapter = V1BondUniverseSnapshotMappingHistoryAdapter(str(db_path))
    rows = adapter.get_history(bond_code="123456")
    assert {row["evidence_source"] for row in rows} == {
        "bond_profile_history", "universe_member_snapshot", "cross_source_check",
    }
    result = CB5MBondUnderlyingResolver(adapter).resolve_underlying(
        bond_code="123456", as_of=AS_OF,
    )
    assert result["status"] == "UNKNOWN"
    assert result["reason_code"] == "BOND_MAPPING_CROSS_SOURCE_CONFLICT"


def test_official_calendar_file_adapter_refuses_incomplete_interim_audit(tmp_path):
    import json
    import pytest
    from backend.strategy_v2.infrastructure.official_cb5m_calendar_file_adapter import (
        OfficialCB5MCalendarFileAdapter,
    )

    path = tmp_path / "calendar.json"
    path.write_text(json.dumps({
        "schema_version": 1,
        "calendar_version": "calendar-2026-v1",
        "published_date": "2025-12-22",
        "supported_from": "2026-01-01",
        "supported_to": "2026-12-31",
        "holiday_ranges": [],
        "annual_schedule_evidence": [{
            "exchange": "SSE", "document_id": "annual-notice",
            "url": "https://example.com/annual",
        }],
        "session_rule_evidence": {
            "SSE": {"document_id": "rule", "url": "https://example.com/rule",
                    "sessions": [{"start": "09:30", "end": "11:30", "state": "MORNING_SESSION"},
                                 {"start": "11:30", "end": "13:00", "state": "LUNCH_BREAK"},
                                 {"start": "13:00", "end": "15:00", "state": "AFTERNOON_SESSION"}]}
        },
        "interim_closure_audit_status": "NOT_EXHAUSTIVE",
    }), encoding="utf-8")
    adapter = OfficialCB5MCalendarFileAdapter(path, exchange="SSE")
    with pytest.raises(ValueError, match="CALENDAR_INTERIM_NOTICE_AUDIT_INCOMPLETE"):
        adapter.fetch_calendar_evidence(as_of=AS_OF)


def test_official_calendar_file_adapter_returns_exchange_specific_rule_evidence(tmp_path):
    import json
    from backend.strategy_v2.application.cb5m_trading_calendar_resolver import (
        CB5MTradingCalendarResolver,
    )
    from backend.strategy_v2.infrastructure.official_cb5m_calendar_file_adapter import (
        OfficialCB5MCalendarFileAdapter,
    )

    path = tmp_path / "calendar.json"
    path.write_text(json.dumps({
        "schema_version": 1,
        "calendar_version": "calendar-2026-v1",
        "published_date": "2025-12-22",
        "supported_from": "2026-01-01",
        "supported_to": "2026-12-31",
        "holiday_ranges": [],
        "annual_schedule_evidence": [{
            "exchange": "SSE", "document_id": "annual-notice",
            "url": "https://example.com/annual",
        }],
        "session_rule_evidence": {
            "SSE": {"document_id": "rule", "url": "https://example.com/rule",
                    "sessions": [{"start": "09:15", "end": "09:25", "state": "PRE_OPEN_AUCTION"},
                                 {"start": "09:30", "end": "11:30", "state": "MORNING_SESSION"},
                                 {"start": "11:30", "end": "13:00", "state": "LUNCH_BREAK"},
                                 {"start": "13:00", "end": "15:00", "state": "AFTERNOON_SESSION"},
                                 {"start": "15:00", "end": "23:59", "state": "AFTER_HOURS"}]}
        },
        "interim_closure_audit_status": "COMPLETE",
    }), encoding="utf-8")
    source = OfficialCB5MCalendarFileAdapter(path, exchange="SSE")
    result = CB5MTradingCalendarResolver(source).resolve_session(as_of=AS_OF)
    assert result["status"] == "VERIFIED"
    assert result["calendar_version"] == "calendar-2026-v1"
    assert result["session_state"] == "MORNING_SESSION"
