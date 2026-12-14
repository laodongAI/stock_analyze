from __future__ import annotations

import sqlite3

from infrastructure.persistence.sqlite.schema_audit import (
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
        "added": {"left": 0, "right": 0, "delta": 0},
        "sample": {"left": 1, "right": 2, "delta": 1},
    }
