from __future__ import annotations

import sqlite3
from pathlib import Path

from infrastructure.persistence.sqlite import (
    SQLiteUnitOfWork,
    strategy_v2_database_path,
)
from infrastructure.persistence.sqlite.schema_audit import (
    backup_database_safely,
    capture_database_snapshot,
)


def test_v1_and_strategy_v2_unit_of_works_are_physically_isolated(tmp_path):
    v1_database = tmp_path / "store.db"
    v2_database = tmp_path / "strategy_v2.db"
    resolved_v2 = strategy_v2_database_path(v2_database)

    assert str(v1_database.resolve()) != str(Path(resolved_v2).resolve())

    with SQLiteUnitOfWork(
        v1_database, timeout=30, busy_timeout_ms=30000, foreign_keys=False,
    ) as v1:
        v1.connection.execute(
            "CREATE TABLE v1_only (value TEXT NOT NULL)"
        )
        v1.connection.execute(
            "INSERT INTO v1_only(value) VALUES ('legacy')"
        )

    with SQLiteUnitOfWork(
        resolved_v2, timeout=10, busy_timeout_ms=10000, foreign_keys=True,
    ) as v2:
        v2.connection.execute(
            "CREATE TABLE v2_only (value TEXT NOT NULL)"
        )
        v2.connection.execute(
            "INSERT INTO v2_only(value) VALUES ('strategy')"
        )

    with sqlite3.connect(v1_database) as v1:
        assert v1.execute("SELECT value FROM v1_only").fetchone() == ("legacy",)
        assert v1.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='v2_only'"
        ).fetchone() is None

    with sqlite3.connect(resolved_v2) as v2:
        assert v2.execute("SELECT value FROM v2_only").fetchone() == ("strategy",)
        assert v2.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='v1_only'"
        ).fetchone() is None



def test_safe_copies_preserve_independent_v1_and_v2_database_identity(tmp_path):
    v1 = tmp_path / "store.db"
    v2 = tmp_path / "strategy_v2.db"
    v1_copy = tmp_path / "safe" / "store.db"
    v2_copy = tmp_path / "safe" / "strategy_v2.db"

    with SQLiteUnitOfWork(v1, foreign_keys=False) as unit:
        unit.connection.execute("CREATE TABLE v1_only (value TEXT NOT NULL)")
        unit.connection.execute("INSERT INTO v1_only VALUES ('legacy-v1')")
    with SQLiteUnitOfWork(v2, foreign_keys=True) as unit:
        unit.connection.execute("CREATE TABLE v2_only (value TEXT NOT NULL)")
        unit.connection.execute("INSERT INTO v2_only VALUES ('strategy-v2')")

    v1_result = backup_database_safely(v1, v1_copy)
    v2_result = backup_database_safely(v2, v2_copy)
    assert v1_result["integrity_check"] == "ok"
    assert v2_result["integrity_check"] == "ok"

    v1_snapshot = capture_database_snapshot(v1_copy, include_row_counts=True)
    v2_snapshot = capture_database_snapshot(v2_copy, include_row_counts=True)
    v1_tables = {item["name"] for item in v1_snapshot["schema"] if item["type"] == "table"}
    v2_tables = {item["name"] for item in v2_snapshot["schema"] if item["type"] == "table"}
    assert v1_tables == {"v1_only"}
    assert v2_tables == {"v2_only"}
    assert v1_snapshot["row_counts"] == {"v1_only": 1}
    assert v2_snapshot["row_counts"] == {"v2_only": 1}

    with sqlite3.connect(v1_copy) as copied_v1:
        assert copied_v1.execute("SELECT value FROM v1_only").fetchone() == ("legacy-v1",)
        assert copied_v1.execute(
            "SELECT 1 FROM sqlite_master WHERE name='v2_only'"
        ).fetchone() is None
    with sqlite3.connect(v2_copy) as copied_v2:
        assert copied_v2.execute("SELECT value FROM v2_only").fetchone() == ("strategy-v2",)
        assert copied_v2.execute(
            "SELECT 1 FROM sqlite_master WHERE name='v1_only'"
        ).fetchone() is None
