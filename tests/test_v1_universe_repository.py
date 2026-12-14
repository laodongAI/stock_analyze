from __future__ import annotations

import sqlite3

import pandas as pd

from infrastructure.persistence.repositories.v1_universe import (
    SQLiteV1UniverseRepository,
)


def _repository():
    connection = sqlite3.connect(":memory:")
    connection.executescript("""
        CREATE TABLE fetch_log(key TEXT PRIMARY KEY, last_date TEXT NOT NULL);
        CREATE TABLE universe(
            code TEXT PRIMARY KEY, name TEXT, stock_code TEXT, stock_name TEXT,
            industry TEXT, convert_price REAL, updated_at TEXT
        );
        CREATE TABLE universe_snapshot(snapshot_date TEXT PRIMARY KEY, count INTEGER);
    """)
    return connection, SQLiteV1UniverseRepository(lambda: connection)


def test_universe_repository_upserts_and_preserves_existing_industry():
    connection, repository = _repository()
    try:
        rows = [("123001", "测试转债", "600001", "测试正股", "银行",
                 10.5, "2026-12-14T10:00:00")]
        repository.upsert_universe(rows, "2026-12-14")
        updated = [("123001", "测试转债新名", "600001", "测试正股",
                    None, 11.0, "2026-12-14T11:00:00")]
        repository.upsert_universe(updated, "2026-12-14")

        universe = repository.load_universe()
        assert len(universe) == 1
        assert universe.iloc[0]["name"] == "测试转债新名"
        assert universe.iloc[0]["convert_price"] == 11.0
        assert universe.iloc[0]["industry"] == "银行"
        assert repository.set_industry("600001", "证券") is None
        assert repository.load_universe().iloc[0]["industry"] == "证券"
        assert connection.execute(
            "SELECT count FROM universe_snapshot WHERE snapshot_date='2026-12-14'"
        ).fetchone()[0] == 1
    finally:
        connection.close()


def test_universe_repository_fetch_marker_is_idempotent():
    connection, repository = _repository()
    try:
        assert repository.fetched_today("universe") is False
        repository.mark_fetched("universe")
        assert repository.fetched_today("universe") is True
        repository.mark_fetched("universe")
        assert connection.execute(
            "SELECT COUNT(*) FROM fetch_log WHERE key='universe'"
        ).fetchone()[0] == 1
    finally:
        connection.close()
