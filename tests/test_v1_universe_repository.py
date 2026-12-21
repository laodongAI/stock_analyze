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
        CREATE TABLE universe_snapshot_history(
            snapshot_date TEXT PRIMARY KEY, snapshot_id TEXT NOT NULL UNIQUE,
            captured_at TEXT NOT NULL, member_count INTEGER NOT NULL,
            content_sha256 TEXT NOT NULL, schema_version INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE universe_member_snapshot(
            snapshot_date TEXT NOT NULL, code TEXT NOT NULL, name TEXT NOT NULL,
            stock_code TEXT NOT NULL, stock_name TEXT NOT NULL, industry TEXT,
            convert_price REAL, observed_at TEXT NOT NULL,
            PRIMARY KEY(snapshot_date, code)
        );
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


def test_universe_repository_persists_immutable_daily_membership_snapshot():
    connection, repository = _repository()
    try:
        first = [
            ("123001", "转债甲", "600001", "正股甲", "银行", 10.5,
             "2026-12-21T09:30:00"),
            ("123002", "转债乙", "600002", "正股乙", "证券", 11.5,
             "2026-12-21T09:30:00"),
        ]
        repository.upsert_universe(first, "2026-12-21")
        captured = repository.load_snapshot_as_of("2026-12-21T10:00:00")
        assert captured is not None
        assert captured["member_count"] == 2
        assert len(captured["members"]) == 2
        assert captured["is_exact_date"] is True
        assert captured["historical_backfill_available"] is False

        # A later same-day current-universe refresh must not rewrite the captured
        # daily point-in-time membership snapshot.
        refreshed = [
            ("123001", "转债甲新名称", "600001", "正股甲", "银行", 10.8,
             "2026-12-21T14:00:00"),
        ]
        repository.upsert_universe(refreshed, "2026-12-21")
        after_refresh = repository.load_snapshot_as_of("2026-12-21")
        assert after_refresh["snapshot_id"] == captured["snapshot_id"]
        assert after_refresh["member_count"] == 2
        assert [item["code"] for item in after_refresh["members"]] == [
            "123001", "123002"
        ]
        assert repository.load_universe().iloc[0]["name"] == "转债甲新名称"
    finally:
        connection.close()


def test_universe_repository_as_of_never_uses_future_snapshot():
    connection, repository = _repository()
    try:
        repository.upsert_universe(
            [("123001", "转债甲", "600001", "正股甲", "银行", 10.5,
              "2026-12-21T09:30:00")],
            "2026-12-21",
        )
        assert repository.load_snapshot_as_of("2026-12-20") is None
        assert repository.load_snapshot_as_of("2026-12-22")["snapshot_date"] == "2026-12-21"
    finally:
        connection.close()
