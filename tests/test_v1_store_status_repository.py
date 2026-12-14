from __future__ import annotations

import sqlite3

from infrastructure.persistence.repositories.v1_store_status import (
    SQLiteV1StoreStatusRepository,
)


def test_v1_store_status_repository_reports_counts_and_tick_state(tmp_path):
    database = tmp_path / "store.db"
    connection = sqlite3.connect(database)
    connection.executescript("""
        CREATE TABLE universe(code TEXT,stock_code TEXT,industry TEXT);
        CREATE TABLE daily_bar(asset TEXT,code TEXT,date TEXT);
        CREATE TABLE minute_bar(asset TEXT,code TEXT,period TEXT,dt TEXT);
        CREATE TABLE sync_state(name TEXT PRIMARY KEY,state TEXT,updated_at TEXT);
        INSERT INTO universe VALUES('123001','600001','电子');
        INSERT INTO universe VALUES('123002','','');
        INSERT INTO daily_bar VALUES('bond','123001','2026-12-14');
        INSERT INTO daily_bar VALUES('sector','电子','2026-12-14');
        INSERT INTO minute_bar VALUES('bond','123001','5','2026-12-14 09:35:00');
        INSERT INTO sync_state VALUES(
            'market_tick','{"last_ts":"2026-12-14 15:00:00","last_rows":318,"total_rows":9000}','t0'
        );
    """)
    connection.commit()
    connection.close()

    connection = sqlite3.connect(database)
    repository = SQLiteV1StoreStatusRepository(
        lambda: connection, str(database), tick_retain_days=100,
    )
    try:
        status = repository.status()
        assert status["bonds"] == 2
        assert status["mapped"] == 1
        assert status["industries"] == 1
        assert status["sectors"] == 1
        assert status["daily_bars"] == 2
        assert status["minute_bars"] == 1
        assert status["tick_last_rows"] == 318
        assert status["tick_total_rows"] == 9000
        assert status["tick_retain_days"] == 100
        assert status["db_mb"] > 0
    finally:
        connection.close()


def test_v1_store_status_repository_degrades_corrupt_tick_state_to_defaults(tmp_path):
    database = tmp_path / "corrupt.db"
    connection = sqlite3.connect(database)
    connection.executescript("""
        CREATE TABLE universe(code TEXT,stock_code TEXT,industry TEXT);
        CREATE TABLE daily_bar(asset TEXT,code TEXT,date TEXT);
        CREATE TABLE minute_bar(asset TEXT,code TEXT,period TEXT,dt TEXT);
        CREATE TABLE sync_state(name TEXT PRIMARY KEY,state TEXT,updated_at TEXT);
        INSERT INTO sync_state VALUES('market_tick','{invalid','t0');
    """)
    connection.commit()
    connection.close()
    connection = sqlite3.connect(database)
    repository = SQLiteV1StoreStatusRepository(
        lambda: connection, str(database),
    )
    try:
        assert repository.tick_status() == {
            "tick_last_ts": None, "tick_last_rows": 0,
            "tick_total_rows": 0, "tick_retain_days": 100,
        }
    finally:
        connection.close()
