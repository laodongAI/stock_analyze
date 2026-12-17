from __future__ import annotations

import sqlite3
from pathlib import Path

from scripts.audit_backend_architecture import inspect_tree
from scripts.audit_legacy_databases import inspect_database


def test_legacy_database_inventory_is_read_only_and_reports_schema(tmp_path: Path) -> None:
    database = tmp_path / "legacy.db"
    with sqlite3.connect(database) as connection:
        connection.executescript(
            """
            PRAGMA foreign_keys = ON;
            CREATE TABLE account (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
            CREATE TABLE trade (
                id INTEGER PRIMARY KEY,
                account_id INTEGER NOT NULL REFERENCES account(id),
                amount REAL NOT NULL
            );
            CREATE INDEX ix_trade_account ON trade(account_id);
            INSERT INTO account(id, name) VALUES (1, 'paper');
            INSERT INTO trade(id, account_id, amount) VALUES (10, 1, 12.5);
            """
        )

    before = database.read_bytes()
    report = inspect_database(database)
    after = database.read_bytes()

    assert report["status"] == "ok"
    assert report["integrity_check"] == ["ok"]
    assert report["foreign_key_violation_count"] == 0
    assert report["schema_sha256"]
    tables = {item["name"]: item for item in report["tables"]}
    assert tables["account"]["row_count"] == 1
    assert tables["trade"]["row_count"] == 1
    assert tables["trade"]["foreign_keys"][0]["table"] == "account"
    assert any(index["name"] == "ix_trade_account" for index in tables["trade"]["indexes"])
    assert before == after


def test_legacy_database_inventory_reports_missing_file(tmp_path: Path) -> None:
    report = inspect_database(tmp_path / "missing.db")
    assert report["status"] == "missing"


def test_backend_architecture_audit_groups_legacy_imports_by_layer(tmp_path: Path) -> None:
    backend = tmp_path / "backend"
    (backend / "application" / "services").mkdir(parents=True)
    (backend / "domains" / "strategy").mkdir(parents=True)
    (backend / "stock_analysis").mkdir(parents=True)
    (backend / "strategy_v2" / "application").mkdir(parents=True)

    (backend / "application" / "services" / "use_case.py").write_text(
        "from stock_analysis import data\n", encoding="utf-8"
    )
    (backend / "domains" / "strategy" / "rules.py").write_text(
        "from backend.infrastructure.persistence import repository\n", encoding="utf-8"
    )
    (backend / "strategy_v2" / "application" / "service.py").write_text(
        "from strategy_v2.domain import models\n", encoding="utf-8"
    )
    (backend / "stock_analysis" / "data.py").write_text(
        "VALUE = 1\n", encoding="utf-8"
    )

    report = inspect_tree(tmp_path)
    assert report["backend_python_file_count"] == 4
    assert report["legacy_import_reference_count"] == 2
    assert report["legacy_imports_by_source_layer"]["application"] == {
        "stock_analysis": 1
    }
    assert report["legacy_imports_by_source_layer"]["strategy_v2"] == {
        "strategy_v2.domain": 1
    }
    assert report["syntax_error_count"] == 0


def test_backend_architecture_audit_reports_syntax_errors(tmp_path: Path) -> None:
    backend = tmp_path / "backend"
    (backend / "application").mkdir(parents=True)
    (backend / "application" / "broken.py").write_text("def broken(:\n    pass\n", encoding="utf-8")

    report = inspect_tree(tmp_path)

    assert report["syntax_error_count"] == 1
    assert report["syntax_errors"][0]["path"] == "backend/application/broken.py"



def test_backend_architecture_audit_does_not_exclude_repo_under_venv_parent(tmp_path: Path) -> None:
    project = tmp_path / "venv" / "checkout"
    backend = project / "backend" / "application"
    backend.mkdir(parents=True)
    (backend / "service.py").write_text("VALUE = 1\\n", encoding="utf-8")

    report = inspect_tree(project)

    assert report["backend_python_file_count"] == 1
    assert report["package_python_file_counts"]["application"] == 1
