from __future__ import annotations

import sqlite3

from infrastructure.persistence.repositories.v1_backtest_pools import (
    SQLiteV1BacktestPoolRepository,
)


def _repository():
    connection = sqlite3.connect(":memory:")
    connection.executescript("""
        CREATE TABLE backtest_universe_pool(
            id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, pool_type TEXT NOT NULL,
            codes_json TEXT NOT NULL, filters_json TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE backtest_universe_pool_snapshot(
            pool_id TEXT NOT NULL, snapshot_date TEXT NOT NULL,
            captured_at TEXT NOT NULL, codes_json TEXT NOT NULL, source TEXT NOT NULL,
            filters_json TEXT NOT NULL DEFAULT '{}',
            metrics_json TEXT NOT NULL DEFAULT '{}',
            UNIQUE(pool_id,snapshot_date)
        );
        CREATE TABLE bond_profile(
            code TEXT PRIMARY KEY, name TEXT, status TEXT
        );
        CREATE TABLE universe(
            code TEXT PRIMARY KEY, name TEXT
        );
        CREATE TABLE daily_bar(
            asset TEXT NOT NULL, code TEXT NOT NULL, date TEXT NOT NULL,
            open REAL, high REAL, low REAL, close REAL, volume REAL
        );
    """)
    return connection, SQLiteV1BacktestPoolRepository(lambda: connection)


def test_static_pool_repository_preserves_saved_and_as_of_snapshots():
    connection, repository = _repository()
    try:
        saved = repository.save_backtest_universe_pool(
            "低价反弹观察池", ["123001", "123002"], "pool-1",
        )
        assert saved["pool_type"] == "static"
        assert saved["codes"] == ["123001", "123002"]
        assert saved["snapshot_available"] is True

        listing = repository.list_backtest_universe_pools()
        assert listing[0]["id"] == "pool-1"
        assert listing[0]["count"] == 2

        historical = repository.get_backtest_universe_pool("pool-1", "2999-01-01")
        assert historical["snapshot_available"] is True
        assert historical["codes"] == ["123001", "123002"]
        assert repository.list_backtest_universe_pool_snapshots(
            "pool-1", "2000-01-01", "2999-01-01"
        )[0]["source"] == "pool_saved"

        assert repository.delete_backtest_universe_pool("pool-1") is True
        assert repository.delete_backtest_universe_pool("pool-1") is False
    finally:
        connection.close()


def test_backtest_pool_repository_validates_codes_and_reads_bond_universe():
    connection, repository = _repository()
    try:
        for args in [
            ("", ["123001"], None),
            ("非法代码池", ["123"], None),
            ("空池", [], None),
        ]:
            try:
                repository.save_backtest_universe_pool(*args)
            except ValueError:
                pass
            else:
                raise AssertionError("invalid static pool must be rejected")

        connection.executemany(
            "INSERT INTO bond_profile(code,name,status) VALUES(?,?,?)",
            [("123001", "转债A", "active"), ("123002", "转债B", "delisted")],
        )
        connection.execute("INSERT INTO universe(code,name) VALUES(?,?)", ("123003", "转债C"))
        active = repository.list_backtest_universe_codes("active")
        assert active["codes"] == ["123001", "123003"]
        all_rows = repository.list_backtest_universe_codes("all")
        assert all_rows["total"] == 3
        assert repository.list_backtest_universe_codes("delisted")["codes"] == ["123002"]
    finally:
        connection.close()


def test_backtest_pool_repository_lists_real_bond_daily_trading_dates():
    connection, repository = _repository()
    try:
        connection.executemany(
            "INSERT INTO daily_bar(asset,code,date) VALUES(?,?,?)",
            [("bond", "123001", "2026-12-11"),
             ("bond", "123001", "2026-12-14"),
             ("stock", "600001", "2026-12-14")],
        )
        assert repository.list_bond_daily_trading_dates(
            "2026-12-10", "2026-12-14"
        ) == ["2026-12-11", "2026-12-14"]
    finally:
        connection.close()
