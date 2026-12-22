from __future__ import annotations

import json

from backend.strategy_v2.application.strategy_file_import import scan_strategy_data_files
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository


def _write_strategy(path, *, strategy_id="selection.demo", value=True):
    path.write_text(json.dumps({
        "schema_version": 1,
        "namespace": "tests.scan",
        "strategies": [{
            "strategy_id": strategy_id,
            "name": "扫描测试选债策略",
            "strategy_type": "selection",
            "expression": {"type": "literal", "value": value},
        }],
    }), encoding="utf-8")


def test_scan_reports_new_and_existing_strategy_without_writes(tmp_path):
    database = tmp_path / "strategy_v2.db"
    data_dir = tmp_path / "strategy_data"
    data_dir.mkdir()
    source = data_dir / "strategies.json"
    _write_strategy(source)
    repository = SQLiteStrategyRepository(str(database))

    first = scan_strategy_data_files(data_dir, repository)
    assert first[0]["status"] == "ready"
    assert first[0]["counts"]["create_asset"] == 1
    assert repository.list_assets() == []

    from backend.strategy_v2.application.strategy_file_import import import_strategy_document
    import_strategy_document(repository, source)
    second = scan_strategy_data_files(data_dir, repository)
    assert second[0]["counts"]["already_present"] == 1
    assert second[0]["counts"]["create_asset"] == 0


def test_scan_reports_invalid_files_and_ignores_catalog_and_schema(tmp_path):
    data_dir = tmp_path / "strategy_data"
    data_dir.mkdir()
    (data_dir / "strategies.json").write_text("{broken", encoding="utf-8")
    (data_dir / "catalog.json").write_text("{}", encoding="utf-8")
    (data_dir / "strategy-data.schema.json").write_text("{}", encoding="utf-8")

    rows = scan_strategy_data_files(data_dir)

    assert len(rows) == 1
    assert rows[0]["file_name"] == "strategies.json"
    assert rows[0]["status"] == "invalid"
    assert "JSON" in rows[0]["error"]


def test_scan_without_database_never_claims_database_diff(tmp_path):
    data_dir = tmp_path / "strategy_data"
    data_dir.mkdir()
    _write_strategy(data_dir / "strategies.json")

    rows = scan_strategy_data_files(data_dir)

    assert rows[0]["status"] == "database_unavailable"
    assert rows[0]["plan"] == []


def test_scan_classifies_database_identity_conflict_separately_from_invalid_file(tmp_path):
    from backend.strategy_v2.application.strategy_file_import import scan_strategy_data_files

    data_dir = tmp_path / "strategy_data"
    data_dir.mkdir()
    _write_strategy(data_dir / "strategies.json")
    repository = SQLiteStrategyRepository(str(tmp_path / "strategy_v2.db"))

    class ConflictingRepository:
        def find_asset_by_import_identity(self, namespace, strategy_id):
            return {"strategy_type": "buy", "asset_id": "existing", "latest_version": 1}

    rows = scan_strategy_data_files(data_dir, ConflictingRepository())

    assert rows[0]["status"] == "conflict"
    assert "策略类型不可变" in rows[0]["error"]
    assert rows[0]["file_sha256"]


def test_scan_classifies_database_read_errors_separately(tmp_path):
    from backend.strategy_v2.application.strategy_file_import import scan_strategy_data_files

    data_dir = tmp_path / "strategy_data"
    data_dir.mkdir()
    _write_strategy(data_dir / "strategies.json")

    class BrokenRepository:
        def find_asset_by_import_identity(self, namespace, strategy_id):
            import sqlite3
            raise sqlite3.OperationalError("database is locked")

    rows = scan_strategy_data_files(data_dir, BrokenRepository())

    assert rows[0]["status"] == "database_error"
    assert "差异读取失败" in rows[0]["error"]
