from __future__ import annotations

import json

import pytest
from fastapi import HTTPException

from backend.api.v1.routers import strategy_v2 as router
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository


def _write_strategy_file(directory):
    path = directory / "strategies.json"
    path.write_text(json.dumps({
        "schema_version": 1,
        "namespace": "tests.api-import",
        "strategies": [{
            "strategy_id": "selection.api-demo",
            "name": "API 扫描测试策略",
            "strategy_type": "selection",
            "expression": {"type": "literal", "value": True},
        }],
    }, ensure_ascii=False), encoding="utf-8")
    return path


def test_scan_api_is_read_only_when_v2_database_does_not_exist(tmp_path, monkeypatch):
    data_dir = tmp_path / "strategy_data" / "v2"
    data_dir.mkdir(parents=True)
    _write_strategy_file(data_dir)
    database = tmp_path / "missing" / "strategy_v2.db"
    monkeypatch.setattr(router, "_strategy_data_root", lambda: data_dir)
    monkeypatch.setattr(router, "_strategy_database_file", lambda: database)

    result = router.scan_strategy_data_files_api()

    assert result["database_available"] is False
    assert result["summary"]["database_unavailable_count"] == 1
    assert not database.exists()


def test_import_api_requires_explicit_confirmation_and_rejects_path_traversal():
    with pytest.raises(HTTPException) as missing_confirmation:
        router.import_strategy_data_file({"file_name": "strategies.json"})
    assert missing_confirmation.value.status_code == 400

    with pytest.raises(HTTPException) as traversal:
        router.import_strategy_data_file({"file_name": "../strategies.json", "confirm": True})
    assert traversal.value.status_code == 422


def test_import_api_uses_fixed_root_and_versioned_importer(tmp_path, monkeypatch):
    data_dir = tmp_path / "strategy_data" / "v2"
    data_dir.mkdir(parents=True)
    _write_strategy_file(data_dir)
    database = tmp_path / "strategy_v2.db"
    monkeypatch.setattr(router, "_strategy_data_root", lambda: data_dir)
    monkeypatch.setattr(router, "_strategy_database_file", lambda: database)

    result = router.import_strategy_data_file({"file_name": "strategies.json", "confirm": True})

    assert result["ok"] is True
    assert result["report"]["created"] == 1
    repository = SQLiteStrategyRepository(str(database), initialize=False)
    assert len(repository.list_assets()) == 1
    assert result["report"]["verification"]["all_strategy_versions_present"] is True


def test_scan_api_returns_database_diff_without_importing(tmp_path, monkeypatch):
    data_dir = tmp_path / "strategy_data" / "v2"
    data_dir.mkdir(parents=True)
    _write_strategy_file(data_dir)
    database = tmp_path / "strategy_v2.db"
    SQLiteStrategyRepository(str(database))
    monkeypatch.setattr(router, "_strategy_data_root", lambda: data_dir)
    monkeypatch.setattr(router, "_strategy_database_file", lambda: database)

    result = router.scan_strategy_data_files_api()

    assert result["database_available"] is True
    assert result["files"][0]["status"] == "ready"
    assert result["files"][0]["counts"]["create_asset"] == 1
    repository = SQLiteStrategyRepository(str(database), initialize=False)
    assert repository.list_assets() == []
