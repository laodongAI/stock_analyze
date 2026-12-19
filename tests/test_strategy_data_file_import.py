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



def test_partial_import_failure_resumes_without_duplicate_versions(tmp_path, monkeypatch):
    database = tmp_path / "strategy_v2.db"
    data_file = tmp_path / "strategies.json"
    payload = {
        "schema_version": 1,
        "namespace": "tests.resume",
        "strategies": [
            {"strategy_id": "selection.one", "name": "选债一", "strategy_type": "selection",
             "expression": {"type": "literal", "value": True}},
            {"strategy_id": "selection.two", "name": "选债二", "strategy_type": "selection",
             "expression": {"type": "literal", "value": False}},
        ],
    }
    data_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    repository = SQLiteStrategyRepository(str(database))
    original = repository.create_asset
    calls = {"count": 0}

    def fail_second(**kwargs):
        calls["count"] += 1
        if calls["count"] == 2:
            raise RuntimeError("simulated interruption")
        return original(**kwargs)

    monkeypatch.setattr(repository, "create_asset", fail_second)
    with pytest.raises(RuntimeError, match="simulated interruption"):
        import_strategy_document(repository, data_file)
    assert len(repository.list_assets()) == 1
    assert repository.get_strategy_data_import(
        __import__("hashlib").sha256(data_file.read_bytes()).hexdigest()
    ) is None

    monkeypatch.setattr(repository, "create_asset", original)
    resumed = import_strategy_document(repository, data_file)
    assert resumed["created"] == 1
    assert resumed["unchanged"] == 1
    assert len(repository.list_assets()) == 2
    assert resumed["verification"]["all_strategy_versions_present"] is True


def test_concurrent_same_file_import_is_idempotent(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    database = tmp_path / "strategy_v2.db"
    data_file = tmp_path / "strategies.json"
    _write(data_file)
    repository_a = SQLiteStrategyRepository(str(database))
    repository_b = SQLiteStrategyRepository(str(database))

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(
            lambda repository: import_strategy_document(repository, data_file),
            (repository_a, repository_b),
        ))

    assert len(repository_a.list_assets()) == 1
    asset = repository_a.find_asset_by_import_identity("tests.import", "selection.demo")
    assert asset is not None
    assert len(repository_a.list_versions(asset["asset_id"])) == 1
    assert repository_a.get_strategy_data_import(results[0]["file_sha256"]) is not None



def test_dry_run_does_not_initialize_an_empty_v2_database(tmp_path):
    import sqlite3

    database = tmp_path / "empty_strategy_v2.db"
    with sqlite3.connect(database):
        pass
    data_file = tmp_path / "strategies.json"
    _write(data_file)
    repository = SQLiteStrategyRepository(str(database), initialize=False)

    report = import_strategy_document(repository, data_file, dry_run=True)

    assert report["status"] == "dry_run"
    assert report["database_before"]["asset_count"] == 0
    with sqlite3.connect(database) as connection:
        tables = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    assert tables == []



def test_import_report_reconciles_before_and_after_database_snapshots(tmp_path):
    database = tmp_path / "strategy_v2.db"
    data_file = tmp_path / "strategies.json"
    _write(data_file)
    repository = SQLiteStrategyRepository(str(database))

    result = import_strategy_document(repository, data_file)

    assert result["database_before"]["asset_count"] == 0
    assert result["database_before"]["version_count"] == 0
    assert result["database_after"]["asset_count"] == 1
    assert result["database_after"]["version_count"] == 1
    assert result["database_delta"] == {"assets": 1, "versions": 1}
    assert result["verification"]["all_strategy_versions_present"] is True
    assert result["verification"]["snapshot_digest_changed_or_empty_import"] is True


def test_import_identity_cannot_change_strategy_type(tmp_path):
    database = tmp_path / "strategy_v2.db"
    data_file = tmp_path / "strategies.json"
    _write(data_file)
    repository = SQLiteStrategyRepository(str(database))
    import_strategy_document(repository, data_file)

    payload = json.loads(data_file.read_text(encoding="utf-8"))
    payload["strategies"][0]["strategy_type"] = "buy"
    data_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(ValueError, match="策略类型不可变"):
        import_strategy_document(repository, data_file)
    asset = repository.find_asset_by_import_identity("tests.import", "selection.demo")
    assert asset is not None
    assert asset["strategy_type"] == "selection"
    assert asset["latest_version"] == 1
