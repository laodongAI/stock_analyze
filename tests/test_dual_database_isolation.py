from __future__ import annotations

import sqlite3
from pathlib import Path

from infrastructure.persistence.sqlite import (
    SQLiteUnitOfWork,
    strategy_v2_database_path,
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
