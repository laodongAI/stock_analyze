from __future__ import annotations

import json

import pytest

from backend.strategy_v2.application.strategy_file_import import (
    import_strategy_document,
)
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository


def _write(path, expression=None):
    payload = {
        "schema_version": 1,
        "namespace": "tests.import",
        "strategies": [{
            "strategy_id": "selection.demo",
            "name": "测试选债策略",
            "strategy_type": "selection",
            "description": "import fixture",
            "expression": expression or {"type": "literal", "value": True},
        }],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def test_strategy_file_import_is_dry_run_then_idempotent(tmp_path):
    database = tmp_path / "strategy_v2.db"
    data_file = tmp_path / "strategies.json"
    _write(data_file)
    repository = SQLiteStrategyRepository(str(database))

    dry = import_strategy_document(repository, data_file, dry_run=True)
    assert dry["status"] == "dry_run"
    assert dry["plan"][0]["action"] == "create_asset"
    assert repository.list_assets() == []

    applied = import_strategy_document(repository, data_file)
    assert applied["created"] == 1
    assert len(repository.list_assets()) == 1
    repeated = import_strategy_document(repository, data_file)
    assert repeated["status"] == "already_imported"
    assert len(repository.list_assets()) == 1


def test_changed_strategy_file_appends_immutable_version(tmp_path):
    database = tmp_path / "strategy_v2.db"
    data_file = tmp_path / "strategies.json"
    _write(data_file)
    repository = SQLiteStrategyRepository(str(database))
    import_strategy_document(repository, data_file)

    _write(data_file, {"type": "literal", "value": False})
    changed = import_strategy_document(repository, data_file)
    assert changed["versions_appended"] == 1
    asset = repository.find_asset_by_import_identity("tests.import", "selection.demo")
    assert asset is not None
    versions = repository.list_versions(asset["asset_id"])
    assert {version["version"] for version in versions} == {1, 2}


def test_invalid_strategy_expression_is_rejected_before_writes(tmp_path):
    database = tmp_path / "strategy_v2.db"
    data_file = tmp_path / "strategies.json"
    _write(data_file, {"type": "feature", "key": "feature.not.registered"})
    repository = SQLiteStrategyRepository(str(database))
    with pytest.raises(ValueError, match="静态校验失败"):
        import_strategy_document(repository, data_file)
    assert repository.list_assets() == []

def test_catalog_label_change_is_versioned_and_reflected_on_asset(tmp_path):
    database = tmp_path / "strategy_v2.db"
    data_file = tmp_path / "strategies.json"
    _write(data_file)
    repository = SQLiteStrategyRepository(str(database))
    import_strategy_document(repository, data_file)
    original = repository.find_asset_by_import_identity("tests.import", "selection.demo")

    payload = json.loads(data_file.read_text(encoding="utf-8"))
    payload["strategies"][0]["name"] = "更新后的选债策略"
    payload["strategies"][0]["description"] = "updated description"
    data_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    result = import_strategy_document(repository, data_file)

    assert result["versions_appended"] == 1
    updated = repository.get_asset(original["asset_id"])
    assert updated["name"] == "更新后的选债策略"
    assert updated["description"] == "updated description"
    assert updated["latest_version"] == 2
