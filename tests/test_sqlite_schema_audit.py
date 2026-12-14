from __future__ import annotations

import sqlite3

import pytest

from infrastructure.persistence.sqlite.schema_audit import (
    backup_database_safely,
    capture_database_snapshot,
    compare_database_snapshots,
)


def test_schema_audit_fingerprint_is_stable_and_read_only(tmp_path):
    database = tmp_path / "audit.db"
    with sqlite3.connect(database) as connection:
        connection.executescript("""
            CREATE TABLE ledger(
                id INTEGER PRIMARY KEY,value TEXT NOT NULL
            );
            CREATE INDEX idx_ledger_value ON ledger(value);
            INSERT INTO ledger(value) VALUES('one'),('two');
        """)
    before = database.read_bytes()
    first = capture_database_snapshot(database, include_row_counts=True)
    second = capture_database_snapshot(database, include_row_counts=True)

    assert first["schema_fingerprint"] == second["schema_fingerprint"]
    assert first["row_counts"]["ledger"] == 2
    assert first["journal_mode"].lower() in {"delete", "wal", "truncate", "persist", "memory", "off"}
    assert database.read_bytes() == before


def test_schema_audit_comparison_reports_object_and_row_count_differences(tmp_path):
    left_path = tmp_path / "left.db"
    right_path = tmp_path / "right.db"
    with sqlite3.connect(left_path) as connection:
        connection.executescript("""
            CREATE TABLE sample(id INTEGER PRIMARY KEY,value TEXT);
            INSERT INTO sample(value) VALUES('a');
        """)
    with sqlite3.connect(right_path) as connection:
        connection.executescript("""
            CREATE TABLE sample(id INTEGER PRIMARY KEY,value TEXT,extra TEXT);
            CREATE TABLE added(id INTEGER PRIMARY KEY);
            INSERT INTO sample(value,extra) VALUES('a','x'),('b','y');
        """)
    left = capture_database_snapshot(left_path, include_row_counts=True)
    right = capture_database_snapshot(right_path, include_row_counts=True)
    diff = compare_database_snapshots(left, right)

    assert diff["same_schema"] is False
    assert diff["added"] == [{"type": "table", "name": "added"}]
    assert diff["changed"] == [{"type": "table", "name": "sample"}]
    assert diff["row_count_deltas"] == {
        "sample": {"left": 1, "right": 2, "delta": 1},
    }



def test_safe_backup_includes_committed_wal_rows_and_refuses_overwrite(tmp_path):
    source = tmp_path / "live.db"
    destination = tmp_path / "safe-copy.db"
    source_connection = sqlite3.connect(source)
    try:
        source_connection.execute("PRAGMA journal_mode=WAL")
        source_connection.execute("CREATE TABLE ledger(value TEXT)")
        source_connection.execute("INSERT INTO ledger VALUES('committed-in-wal')")
        source_connection.commit()
        source_bytes = source.read_bytes()
        wal_path = tmp_path / "live.db-wal"
        wal_bytes = wal_path.read_bytes() if wal_path.exists() else None

        result = backup_database_safely(source, destination)
        assert source.read_bytes() == source_bytes
        if wal_bytes is not None:
            assert wal_path.read_bytes() == wal_bytes
        assert result["integrity_check"] == "ok"
        with sqlite3.connect(destination) as copy:
            assert copy.execute("SELECT value FROM ledger").fetchone() == (
                "committed-in-wal",
            )
        with pytest.raises(FileExistsError):
            backup_database_safely(source, destination)
        with pytest.raises(ValueError):
            backup_database_safely(source, source)
    finally:
        source_connection.close()
