"""Tests for shared SQLite connection and transaction primitives."""
from __future__ import annotations

import ast
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from infrastructure.persistence.sqlite import (
    connect_sqlite,
    execute_schema_transaction,
    strategy_v2_database_path,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_connection_factory_applies_explicit_v2_repository_policy(tmp_path):
    database = tmp_path / "connection.db"
    with closing(connect_sqlite(
        database,
        timeout=10,
        isolation_level=None,
        busy_timeout_ms=10000,
        foreign_keys=True,
    )) as connection:
        assert connection.isolation_level is None
        assert connection.row_factory is sqlite3.Row
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 10000
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        connection.execute("CREATE TABLE sample (value TEXT NOT NULL)")
        connection.execute("INSERT INTO sample(value) VALUES (?)", ("stable",))
        assert connection.in_transaction is False
        assert connection.execute("SELECT value FROM sample").fetchone()["value"] == "stable"


def test_connection_factory_preserves_legacy_implicit_transaction_mode(tmp_path):
    database = tmp_path / "implicit.db"
    with closing(connect_sqlite(database)) as connection:
        connection.execute("CREATE TABLE sample (value TEXT NOT NULL)")
        connection.commit()

    with closing(connect_sqlite(database, timeout=30, busy_timeout_ms=30000)) as connection:
        assert connection.isolation_level == ""
        connection.execute("INSERT INTO sample(value) VALUES (?)", ("pending",))
        assert connection.in_transaction is True
        connection.rollback()

    with closing(connect_sqlite(database)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM sample").fetchone()[0] == 0


def test_connection_factory_supports_read_only_query_connections(tmp_path):
    database = tmp_path / "readonly.db"
    with closing(connect_sqlite(database)) as connection:
        connection.execute("CREATE TABLE sample (value TEXT NOT NULL)")
        connection.execute("INSERT INTO sample(value) VALUES (?)", ("visible",))
        connection.commit()

    uri = database.resolve().as_uri() + "?mode=ro"
    with closing(connect_sqlite(uri, uri=True, timeout=10, query_only=True)) as connection:
        assert connection.execute("SELECT value FROM sample").fetchone()["value"] == "visible"
        with pytest.raises(sqlite3.OperationalError):
            connection.execute("INSERT INTO sample(value) VALUES ('blocked')")


def test_schema_transaction_executes_trigger_bodies_atomically(tmp_path):
    database = tmp_path / "schema.db"
    with closing(connect_sqlite(database, isolation_level=None)) as connection:
        execute_schema_transaction(connection, """
            CREATE TABLE audit (value TEXT NOT NULL);
            CREATE TABLE source (value TEXT NOT NULL);
            CREATE TRIGGER source_audit AFTER INSERT ON source
            BEGIN
                INSERT INTO audit(value) VALUES (NEW.value);
            END;
        """)
        connection.execute("INSERT INTO source(value) VALUES ('ok')")
        assert connection.execute("SELECT value FROM audit").fetchone()["value"] == "ok"


def test_schema_transaction_rolls_back_partial_ddl(tmp_path):
    database = tmp_path / "rollback.db"
    with closing(connect_sqlite(database, isolation_level=None)) as connection:
        with pytest.raises(sqlite3.OperationalError):
            execute_schema_transaction(connection, """
                CREATE TABLE should_rollback (value TEXT);
                THIS IS NOT VALID SQL;
            """)
        exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='should_rollback'"
        ).fetchone()
        assert exists is None
        assert connection.in_transaction is False



def test_schema_transaction_runs_compatibility_migration_atomically(tmp_path):
    database = tmp_path / "migration.db"
    with closing(connect_sqlite(database, isolation_level=None)) as connection:
        def migrate(db):
            columns = {
                row["name"] for row in db.execute("PRAGMA table_info(sample)")
            }
            if "legacy_value" not in columns:
                db.execute("ALTER TABLE sample ADD COLUMN legacy_value TEXT")

        execute_schema_transaction(
            connection,
            "CREATE TABLE sample (value TEXT NOT NULL);",
            migration=migrate,
        )
        columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(sample)")
        }
        assert columns == {"value", "legacy_value"}
        assert connection.in_transaction is False


def test_schema_transaction_rolls_back_when_compatibility_migration_fails(tmp_path):
    database = tmp_path / "migration-rollback.db"
    with closing(connect_sqlite(database, isolation_level=None)) as connection:
        def fail_migration(_db):
            raise RuntimeError("injected migration failure")

        with pytest.raises(RuntimeError, match="injected migration failure"):
            execute_schema_transaction(
                connection,
                "CREATE TABLE must_rollback (value TEXT);",
                migration=fail_migration,
            )
        exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='must_rollback'"
        ).fetchone()
        assert exists is None
        assert connection.in_transaction is False


def test_schema_transaction_rejects_nested_transaction(tmp_path):
    database = tmp_path / "nested.db"
    with closing(connect_sqlite(database, isolation_level=None)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.ProgrammingError, match="no active transaction"):
            execute_schema_transaction(connection, "CREATE TABLE ignored (value TEXT);")
        connection.rollback()
        assert connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ignored'"
        ).fetchone() is None



def test_strategy_repository_upgrades_legacy_version_table_without_losing_rows(tmp_path):
    from backend.strategy_v2.infrastructure.strategy_repository import (
        SQLiteStrategyRepository,
    )

    database = tmp_path / "legacy-strategy.db"
    with sqlite3.connect(database) as connection:
        connection.executescript(
            """
            CREATE TABLE strategy_assets(
              asset_id TEXT PRIMARY KEY,name TEXT NOT NULL,strategy_type TEXT NOT NULL,
              description TEXT NOT NULL DEFAULT '',status TEXT NOT NULL DEFAULT 'active',
              created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
            CREATE TABLE strategy_versions(
              asset_id TEXT NOT NULL REFERENCES strategy_assets(asset_id),
              version INTEGER NOT NULL CHECK(version>0),expression_json TEXT NOT NULL,
              metadata_json TEXT NOT NULL,dependency_json TEXT NOT NULL,
              content_hash TEXT NOT NULL,created_at TEXT NOT NULL,
              PRIMARY KEY(asset_id,version),UNIQUE(asset_id,content_hash));
            INSERT INTO strategy_assets VALUES(
              'legacy-asset','legacy','buy','','active','t0','t0');
            INSERT INTO strategy_versions VALUES(
              'legacy-asset',1,'{}','{}','{}','legacy-hash','t0');
            """
        )

    repository = SQLiteStrategyRepository(str(database))
    version = repository.get_version("legacy-asset", 1)
    assert version["parent_version"] is None
    assert version["content_hash"] == "legacy-hash"
    with connect_sqlite(database, row_factory=None) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM strategy_versions"
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT parent_version FROM strategy_versions WHERE asset_id='legacy-asset'"
        ).fetchone()[0] is None


def test_backend_uses_one_sqlite_connection_factory():
    backend_root = PROJECT_ROOT / "backend"
    connection_factory = (
        backend_root / "infrastructure" / "persistence" / "sqlite" / "connection.py"
    )
    offenders = []
    for source in backend_root.rglob("*.py"):
        if source == connection_factory or "__pycache__" in source.parts:
            continue
        tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            function = node.func
            if (
                isinstance(function, ast.Attribute)
                and function.attr == "connect"
                and isinstance(function.value, ast.Name)
                and function.value.id == "sqlite3"
            ):
                offenders.append(f"{source.name}:{node.lineno}")
    assert offenders == []


def test_strategy_v2_path_policy_preserves_existing_selection_semantics(
    monkeypatch, tmp_path
):
    monkeypatch.delenv("STRATEGY_V2_DB_PATH", raising=False)
    assert strategy_v2_database_path() == "data_cache/strategy_v2.db"

    monkeypatch.setenv("STRATEGY_V2_DB_PATH", "custom/location.db")
    assert strategy_v2_database_path() == "custom/location.db"
    assert strategy_v2_database_path(tmp_path / "explicit.db") == str(tmp_path / "explicit.db")
    assert strategy_v2_database_path(":memory:") == ":memory:"


def test_legacy_schema_helper_is_a_canonical_module_alias():
    from backend.strategy_v2.infrastructure import sqlite_schema
    from infrastructure.persistence.sqlite import transactions

    assert sqlite_schema is transactions
    assert sqlite_schema.execute_schema_transaction is execute_schema_transaction


def test_strategy_application_does_not_open_sqlite_connections():
    application_root = PROJECT_ROOT / "backend" / "strategy_v2" / "application"
    offenders = []
    for source in application_root.rglob("*.py"):
        if "__pycache__" in source.parts:
            continue
        tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                if any(alias.name == "connect_sqlite" for alias in node.names):
                    offenders.append(f"{source.name}:{node.lineno}:connection factory import")
                if node.module == "sqlite3" and any(
                    alias.name == "connect" for alias in node.names
                ):
                    offenders.append(f"{source.name}:{node.lineno}:sqlite3.connect import")
            if isinstance(node, ast.Call):
                function = node.func
                if (
                    isinstance(function, ast.Attribute)
                    and function.attr == "connect"
                    and isinstance(function.value, ast.Name)
                    and function.value.id == "sqlite3"
                ):
                    offenders.append(f"{source.name}:{node.lineno}:sqlite3.connect call")
    assert offenders == []



def test_unit_of_work_contract_has_one_canonical_application_owner(tmp_path):
    from application.ports.unit_of_work import UnitOfWork
    from backend.strategy_v2.application.ports import unit_of_work as legacy_port
    from infrastructure.persistence.sqlite import SQLiteUnitOfWork

    assert legacy_port is __import__(
        "application.ports.unit_of_work", fromlist=["unit_of_work"]
    )
    assert legacy_port.UnitOfWork is UnitOfWork
    assert isinstance(SQLiteUnitOfWork(tmp_path / "uow.db"), UnitOfWork)


def test_sqlite_unit_of_work_rolls_back_on_exception(tmp_path):
    from infrastructure.persistence.sqlite import SQLiteUnitOfWork

    database = tmp_path / "uow-rollback.db"
    with pytest.raises(RuntimeError, match="injected failure"):
        with SQLiteUnitOfWork(database) as unit:
            unit.connection.execute(
                "CREATE TABLE rollback_probe (value TEXT NOT NULL)"
            )
            unit.connection.execute(
                "INSERT INTO rollback_probe(value) VALUES ('must-not-persist')"
            )
            raise RuntimeError("injected failure")

    with closing(connect_sqlite(database)) as connection:
        assert connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='rollback_probe'"
        ).fetchone() is None


def test_schema_transaction_splits_multiple_statements_on_one_line(tmp_path):
    database = tmp_path / "same-line-schema.db"
    with closing(connect_sqlite(database, isolation_level=None)) as connection:
        execute_schema_transaction(
            connection,
            "CREATE TABLE first_table(value TEXT); CREATE TABLE second_table(value TEXT); "
            "CREATE TABLE literal_table(value TEXT DEFAULT 'left;right');",
        )
        tables = {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert {"first_table", "second_table", "literal_table"} <= tables
        assert connection.execute(
            "SELECT sql FROM sqlite_master WHERE name='literal_table'"
        ).fetchone()["sql"].find("'left;right'") >= 0
        assert connection.in_transaction is False


def test_schema_transaction_keeps_trigger_internal_semicolons_together(tmp_path):
    database = tmp_path / "same-line-trigger.db"
    with closing(connect_sqlite(database, isolation_level=None)) as connection:
        execute_schema_transaction(
            connection,
            "CREATE TABLE audit(value TEXT); CREATE TABLE source(value TEXT); "
            "CREATE TRIGGER source_audit AFTER INSERT ON source BEGIN "
            "INSERT INTO audit(value) VALUES(NEW.value); END; "
            "CREATE INDEX idx_source_value ON source(value);",
        )
        connection.execute("INSERT INTO source(value) VALUES ('ok')")
        assert connection.execute(
            "SELECT value FROM audit"
        ).fetchone()["value"] == "ok"
        assert connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_source_value'"
        ).fetchone() is not None
        assert connection.in_transaction is False


def test_schema_transaction_accepts_final_statement_without_semicolon(tmp_path):
    database = tmp_path / "manifest-schema.db"
    with closing(connect_sqlite(database, isolation_level=None)) as connection:
        execute_schema_transaction(
            connection,
            "CREATE TABLE v1_migration_manifest("
            "source_family TEXT NOT NULL, source_id TEXT NOT NULL, "
            "source_version INTEGER NOT NULL CHECK(source_version>0), "
            "PRIMARY KEY(source_family,source_id,source_version))",
        )
        assert connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='v1_migration_manifest'"
        ).fetchone() is not None
        assert connection.in_transaction is False
