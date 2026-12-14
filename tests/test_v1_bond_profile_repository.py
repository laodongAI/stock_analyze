from __future__ import annotations

import sqlite3

from infrastructure.persistence.repositories.v1_bond_profiles import (
    SQLiteV1BondProfileRepository,
)


def _repository():
    connection = sqlite3.connect(":memory:")
    connection.executescript("""
        CREATE TABLE bond_profile(
            code TEXT PRIMARY KEY, name TEXT, status TEXT, listing_date TEXT,
            delist_date TEXT, expire_date TEXT, rating TEXT, issue_scale REAL,
            coupon_ir REAL, convert_price REAL, stock_code TEXT, stock_name TEXT,
            industry TEXT, updated_at TEXT
        );
        CREATE TABLE bond_profile_history(
            id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT NOT NULL,
            observed_at TEXT NOT NULL, source TEXT NOT NULL,
            profile_json TEXT NOT NULL, change_fields_json TEXT NOT NULL,
            fingerprint TEXT NOT NULL, UNIQUE(code, observed_at, fingerprint)
        );
        CREATE TABLE bond_profile_event_history(
            id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT NOT NULL,
            event_type TEXT NOT NULL, event_status TEXT, announced_date TEXT,
            effective_date TEXT, last_trade_date TEXT, redemption_date TEXT,
            observed_at TEXT NOT NULL, source TEXT NOT NULL, raw_json TEXT NOT NULL,
            UNIQUE(code,event_type,announced_date,effective_date,source)
        );
    """)
    return connection, SQLiteV1BondProfileRepository(lambda: connection)


def _profile(**changes):
    row = {
        "code": "123456", "name": "测试转债", "status": "active",
        "listing_date": "2020-01-01", "delist_date": None,
        "expire_date": "2028-01-01", "rating": "AA",
        "issue_scale": 5.0, "coupon_ir": 1.0, "convert_price": 10.0,
        "stock_code": "600001", "stock_name": "测试正股",
    }
    return {**row, **changes}


def test_bond_profile_repository_preserves_observed_history_and_as_of_rules():
    connection, repository = _repository()
    try:
        repository.upsert_bond_profiles([_profile()])
        repository.upsert_bond_profiles([_profile(rating="AAA")])

        history = repository.get_bond_profile_history("123456")
        assert len(history) == 2
        assert history[0]["profile"]["rating"] == "AAA"
        assert "rating" in history[0]["change_fields"]
        assert repository.get_bond_profile_as_of("123456", "2000-01-01") is None

        current = repository.get_bond_profile_as_of("123456", "2999-01-01")
        assert current["profile"]["rating"] == "AAA"
        assert current["historical_status"] == "active"
        assert current["historical_evidence"] == "observed_version"
    finally:
        connection.close()


def test_bond_profile_repository_preserves_announcement_observation_time():
    connection, repository = _repository()
    try:
        event = {
            "code": "123456", "event_type": "call", "event_status": "announced",
            "announced_date": "2026-11-18", "effective_date": "2026-12-01",
            "last_trade_date": "2026-11-28", "redemption_date": "2026-12-05",
            "raw": {"notice_id": "notice-1"},
        }
        assert repository.upsert_bond_profile_events([event], "eastmoney_notice") == 1
        assert repository.get_bond_profile_events_as_of("123456", "2000-01-01") == []
        visible = repository.get_bond_profile_events_as_of("123456", "2999-01-01")
        assert len(visible) == 1
        assert visible[0]["announced_date"] == "2026-11-18"
        assert visible[0]["effective_date"] == "2026-12-01"
    finally:
        connection.close()


def test_bond_profile_repository_rejects_invalid_event_and_code():
    connection, repository = _repository()
    try:
        invalid = {
            "code": "123456", "event_type": "unknown", "raw": {},
        }
        try:
            repository.upsert_bond_profile_events([invalid], "test")
        except ValueError as exc:
            assert "事件代码或事件类型不合法" in str(exc)
        else:
            raise AssertionError("invalid event must be rejected")
        try:
            repository.get_bond_profile_history("bad")
        except ValueError:
            pass
        else:
            raise AssertionError("invalid bond code must be rejected")
    finally:
        connection.close()
