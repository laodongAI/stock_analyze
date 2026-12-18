from __future__ import annotations

import sqlite3

from stock_analysis import store

from backend.strategy_v2.application.v1_historical_reference_migration import (
    import_v1_historical_records,
)
from backend.strategy_v2.application.v1_migration_audit import (
    audit_v1_strategy_inventory,
)
from backend.strategy_v2.infrastructure.v1_source_database import (
    open_v1_source_readonly,
)


def _tables(database_path: str) -> set[str]:
    with sqlite3.connect(database_path) as connection:
        return {
            str(row[0]) for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }


def test_v1_source_connection_is_read_only(tmp_path):
    path = str(tmp_path / "source-readonly.db")
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE sentinel(value TEXT)")
        connection.execute("INSERT INTO sentinel VALUES('preserve-me')")

    with open_v1_source_readonly(path) as connection:
        assert connection.in_transaction is True
        assert connection.execute("PRAGMA query_only").fetchone()[0] == 1
        assert connection.execute("SELECT value FROM sentinel").fetchone()[0] == "preserve-me"
        try:
            connection.execute("CREATE TABLE forbidden(value TEXT)")
        except sqlite3.OperationalError as exc:
            assert "readonly" in str(exc).lower()
        else:
            raise AssertionError("read-only source connection accepted DDL")

    assert _tables(path) == {"sentinel"}


def test_historical_import_does_not_create_missing_legacy_source_tables(
    tmp_path, monkeypatch,
):
    path = str(tmp_path / "source-no-history-schema.db")
    target = str(tmp_path / "strategy-v2.db")
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE sentinel(value TEXT)")
        connection.execute("INSERT INTO sentinel VALUES('preserve-me')")
    monkeypatch.setattr(store, "DB_PATH", path)
    before = _tables(path)

    result = import_v1_historical_records(target)

    assert result["source_record_count"] == 0
    assert before == _tables(path) == {"sentinel"}


def test_strategy_inventory_does_not_bootstrap_legacy_source_schema(
    tmp_path, monkeypatch,
):
    path = str(tmp_path / "source-inventory-readonly.db")
    target = str(tmp_path / "strategy-v2-target.db")
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE sentinel(value TEXT)")
        connection.execute("INSERT INTO sentinel VALUES('preserve-me')")
    monkeypatch.setattr(store, "DB_PATH", path)
    before = _tables(path)

    result = audit_v1_strategy_inventory(target_database_path=target)

    counts = result["source_inventory"]["history_and_references"]["table_counts"]
    assert counts and all(value == 0 for value in counts.values())
    assert before == _tables(path) == {"sentinel"}
