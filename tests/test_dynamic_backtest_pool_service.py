from __future__ import annotations

import sqlite3
from datetime import datetime

import pytest

from application.services.dynamic_backtest_pools import (
    DynamicBacktestPoolService,
    validate_dynamic_pool_filters,
)
from infrastructure.persistence.repositories.v1_dynamic_backtest_pools import (
    SQLiteV1DynamicBacktestPoolRepository,
)


def _service():
    connection = sqlite3.connect(":memory:")
    connection.executescript("""
        CREATE TABLE backtest_universe_pool(
            id TEXT PRIMARY KEY,name TEXT NOT NULL UNIQUE,pool_type TEXT NOT NULL,
            codes_json TEXT NOT NULL,filters_json TEXT NOT NULL,
            created_at TEXT NOT NULL,updated_at TEXT NOT NULL
        );
        CREATE TABLE backtest_universe_pool_snapshot(
            pool_id TEXT NOT NULL,snapshot_date TEXT NOT NULL,captured_at TEXT NOT NULL,
            codes_json TEXT NOT NULL,source TEXT NOT NULL,
            filters_json TEXT NOT NULL DEFAULT '{}',metrics_json TEXT NOT NULL DEFAULT '{}',
            UNIQUE(pool_id,snapshot_date)
        );
        CREATE TABLE bond_profile(
            code TEXT PRIMARY KEY,name TEXT,status TEXT,listing_date TEXT,
            delist_date TEXT,expire_date TEXT,rating TEXT,issue_scale REAL
        );
        CREATE TABLE daily_bar(asset TEXT,code TEXT,date TEXT,close REAL);
        CREATE TABLE market_tick(code TEXT,ts TEXT,price REAL,amount REAL,premium REAL);
    """)
    connection.executemany(
        """INSERT INTO bond_profile
           (code,name,status,listing_date,expire_date,rating,issue_scale)
           VALUES(?,?,?,?,?,?,?)""",
        [
            ("123001", "甲转债", "active", "2020-01-01", "2030-01-01", "AA", 5.0),
            ("123002", "乙转债", "active", "2020-01-01", "2030-01-01", None, 8.0),
        ],
    )
    connection.executemany(
        "INSERT INTO daily_bar(asset,code,date,close) VALUES(?,?,?,?)",
        [("bond", "123001", "2026-12-14", 105.0)],
    )
    connection.executemany(
        "INSERT INTO market_tick(code,ts,price,amount,premium) VALUES(?,?,?,?,?)",
        [
            ("123001", "2026-12-14 14:55:00", 105.0, 2000000.0, 12.0),
            ("123002", "2026-12-14 14:55:00", 110.0, 3000000.0, 20.0),
        ],
    )
    connection.commit()
    repository = SQLiteV1DynamicBacktestPoolRepository(lambda: connection)
    service = DynamicBacktestPoolService(
        repository, now=lambda: datetime(2026, 12, 14, 16, 0, 0),
    )
    return connection, service


def test_dynamic_pool_validates_and_persists_only_complete_point_in_time_snapshot():
    connection, service = _service()
    try:
        pool = service.save_rule(
            "低溢价动态池",
            {"price": {"min": 100, "max": 108}, "premium": {"max": 15}},
            "dynamic-1",
        )
        assert pool["pool_type"] == "dynamic"
        result = service.evaluate("dynamic-1", "2026-12-14", persist=True)
        assert result["snapshot_available"] is True
        assert result["codes"] == ["123001"]
        assert result["metrics"]["123001"]["bar_date"] == "2026-12-14"
        row = connection.execute(
            "SELECT source,codes_json FROM backtest_universe_pool_snapshot"
        ).fetchone()
        assert row[0] == "dynamic_eod"
        assert row[1] == '["123001"]'
        historical = service.evaluate("dynamic-1", "2026-12-13")\n        assert historical["snapshot_available"] is False\n        assert historical["unknown_metrics"]["price"] == 2
    finally:
        connection.close()


def test_dynamic_pool_unknown_metrics_prevent_persisting_incomplete_snapshot():
    connection, service = _service()
    try:
        service.save_rule("评级池", {"ratings": ["AA"]}, "dynamic-2")
        result = service.evaluate("dynamic-2", "2026-12-14", persist=True)
        assert result["snapshot_available"] is False
        assert result["unknown_metrics"] == {"ratings": 1}
        assert connection.execute(
            "SELECT COUNT(*) FROM backtest_universe_pool_snapshot"
        ).fetchone()[0] == 0
    finally:
        connection.close()


def test_dynamic_pool_filter_validation_rejects_unknown_and_nonfinite_values():
    with pytest.raises(ValueError):
        validate_dynamic_pool_filters({"unsupported": {"min": 1}})
    with pytest.raises(ValueError):
        validate_dynamic_pool_filters({"price": {"min": float("nan")}})
    with pytest.raises(ValueError):
        validate_dynamic_pool_filters({"price": {"min": 10, "max": 5}})
    assert validate_dynamic_pool_filters({"ratings": ["aa", "AA", "A"]}) == {
        "ratings": ["AA", "A"],
    }


def test_capture_all_isolates_pool_failures_and_records_success():
    connection, service = _service()
    try:
        service.save_rule("价格池", {"price": {"min": 100}}, "dynamic-ok")
        service.save_rule("未知池", {"ratings": ["AA"]}, "dynamic-unknown")
        result = service.capture_all("2026-12-14")
        assert result["date"] == "2026-12-14"
        assert result["captured"] == [{"id": "dynamic-ok", "count": 2}]
        assert result["skipped"] == ["dynamic-unknown"]
        assert result["errors"] == []
    finally:
        connection.close()
