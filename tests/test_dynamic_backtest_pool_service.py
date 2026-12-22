from __future__ import annotations

import sqlite3

import pytest

from application.ports.dynamic_backtest_pools import DynamicBacktestPoolRepository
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
        CREATE TABLE bond_profile_history(
            id INTEGER PRIMARY KEY AUTOINCREMENT,code TEXT NOT NULL,
            observed_at TEXT NOT NULL,source TEXT NOT NULL,profile_json TEXT NOT NULL,
            change_fields_json TEXT NOT NULL,fingerprint TEXT NOT NULL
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
    for profile in [
        {"code":"123001","name":"甲转债","status":"active","listing_date":"2020-01-01","delist_date":None,"expire_date":"2030-01-01","rating":"AA","issue_scale":5.0},
        {"code":"123002","name":"乙转债","status":"active","listing_date":"2020-01-01","delist_date":None,"expire_date":"2030-01-01","rating":None,"issue_scale":8.0},
    ]:
        encoded = json.dumps(profile, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        fingerprint = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        connection.execute(
            "INSERT INTO bond_profile_history(code,observed_at,source,profile_json,change_fields_json,fingerprint) VALUES(?,?,?,?,?,?)",
            (profile["code"], "2026-12-14T14:50:00", "test", encoded, "[]", fingerprint),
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
    assert isinstance(repository, DynamicBacktestPoolRepository)
    service = DynamicBacktestPoolService(repository)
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
        historical = service.evaluate("dynamic-1", "2026-12-13")
        assert historical["snapshot_available"] is False
        assert historical["unknown_metrics"] == {"profile": 2}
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



def _file_backtest_pool_database(path):
    connection = sqlite3.connect(path)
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
        CREATE TABLE bond_profile_history(
            id INTEGER PRIMARY KEY AUTOINCREMENT,code TEXT NOT NULL,
            observed_at TEXT NOT NULL,source TEXT NOT NULL,profile_json TEXT NOT NULL,
            change_fields_json TEXT NOT NULL,fingerprint TEXT NOT NULL
        );
        CREATE TABLE daily_bar(asset TEXT,code TEXT,date TEXT,close REAL);
        CREATE TABLE market_tick(code TEXT,ts TEXT,price REAL,amount REAL,premium REAL);
        INSERT INTO backtest_universe_pool VALUES(
            'uow-pool','UOW池','dynamic','[]','{"price":{"min":100}}','t0','t0'
        );
        INSERT INTO bond_profile(code,name,status,listing_date,expire_date,issue_scale)
            VALUES('123001','甲转债','active','2020-01-01','2030-01-01',5);
        INSERT INTO bond_profile_history(code,observed_at,source,profile_json,change_fields_json,fingerprint)
            VALUES('123001','2026-12-14T14:50:00','test',
              '{"code":"123001","name":"甲转债","status":"active","listing_date":"2020-01-01","delist_date":null,"expire_date":"2030-01-01","rating":null,"issue_scale":5}',
              '[]','profile-123001');
        INSERT INTO market_tick(code,ts,price,amount,premium)
            VALUES('123001','2026-12-14 14:55:00',105,2000000,12);
    """)
    connection.commit()
    connection.close()


def test_dynamic_pool_snapshot_read_and_write_share_one_unit_of_work(tmp_path):
    from infrastructure.persistence.sqlite import SQLiteUnitOfWork

    database = tmp_path / "dynamic-pool-uow.db"
    _file_backtest_pool_database(database)
    repository = SQLiteV1DynamicBacktestPoolRepository(
        lambda: sqlite3.connect(database),
    )
    service = DynamicBacktestPoolService(
        repository,
        unit_of_work_factory=lambda: SQLiteUnitOfWork(
            database, timeout=10, foreign_keys=False,
        ),
    )
    result = service.evaluate("uow-pool", "2026-12-14", persist=True)
    assert result["snapshot_available"] is True
    connection = sqlite3.connect(database)
    try:
        snapshot = connection.execute(
            "SELECT codes_json,source FROM backtest_universe_pool_snapshot"
        ).fetchone()
        assert snapshot == ('["123001"]', "dynamic_eod")
    finally:
        connection.close()


def test_dynamic_pool_unit_of_work_rolls_back_snapshot_when_persistence_fails(tmp_path):
    from infrastructure.persistence.sqlite import SQLiteUnitOfWork

    database = tmp_path / "dynamic-pool-uow-rollback.db"
    _file_backtest_pool_database(database)

    class FailingSnapshotRepository(SQLiteV1DynamicBacktestPoolRepository):
        def save_snapshot(self, pool_id, day, codes, filters, metrics, connection=None):
            super().save_snapshot(
                pool_id, day, codes, filters, metrics, connection,
            )
            raise RuntimeError("injected snapshot failure")

    repository = FailingSnapshotRepository(lambda: sqlite3.connect(database))
    service = DynamicBacktestPoolService(
        repository,
        unit_of_work_factory=lambda: SQLiteUnitOfWork(
            database, timeout=10, foreign_keys=False,
        ),
    )
    with pytest.raises(RuntimeError, match="injected snapshot failure"):
        service.evaluate("uow-pool", "2026-12-14", persist=True)
    connection = sqlite3.connect(database)
    try:
        assert connection.execute(
            "SELECT COUNT(*) FROM backtest_universe_pool_snapshot"
        ).fetchone()[0] == 0
    finally:
        connection.close()


def test_dynamic_pool_snapshot_is_immutable_but_idempotent():
    connection, service = _service()
    try:
        service.save_rule("固定快照池", {"price": {"min": 100}}, "dynamic-immutable")
        first = service.evaluate("dynamic-immutable", "2026-12-14", persist=True)
        repeated = service.evaluate("dynamic-immutable", "2026-12-14", persist=True)
        assert repeated["captured_at"] == first["captured_at"]
        with pytest.raises(ValueError, match="禁止覆盖历史快照"):
            service.repository.save_snapshot(
                "dynamic-immutable", "2026-12-14", ["123002"],
                {"price": {"min": 100}}, {"123002": {"price": 110.0}},
            )
        row = connection.execute(
            "SELECT codes_json FROM backtest_universe_pool_snapshot WHERE pool_id=? AND snapshot_date=?",
            ("dynamic-immutable", "2026-12-14"),
        ).fetchone()
        assert row[0] == '["123001","123002"]'
    finally:
        connection.close()


def test_dynamic_pool_rejects_non_finite_numeric_filter_values():
    connection, service = _service()
    try:
        connection.execute(
            "UPDATE market_tick SET amount=? WHERE code=?",
            (float("inf"), "123001"),
        )
        pool = service.save_rule("非有限数池", {"amount": {"min": 1}}, "dynamic-nonfinite")
        result = service.evaluate("dynamic-nonfinite", "2026-12-14")
        assert result["snapshot_available"] is False
        assert result["unknown_metrics"]["amount"] == 1
        assert "123001" not in result["codes"]
    finally:
        connection.close()
