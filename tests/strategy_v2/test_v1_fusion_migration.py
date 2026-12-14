from __future__ import annotations

import pytest

from stock_analysis import store
from backend.strategy_v2.application.v1_fusion_migration import (
    MigrationManifest, import_v1_fusion_versions_native,
)
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository
from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository


@pytest.fixture
def migration_env(tmp_path, monkeypatch):
    old = getattr(store._local, "conn", None)
    if old is not None:
        old.close()
        delattr(store._local, "conn")
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "legacy.db"))
    target = str(tmp_path / "strategy-v2.db")
    yield target
    conn = getattr(store._local, "conn", None)
    if conn is not None:
        conn.close()
        delattr(store._local, "conn")


def test_imports_every_fusion_version_as_blocked_four_part_suite(migration_env):
    store.save_fusion_strategy(
        "fusion_test", "融合测试", "初始版本",
        {"dimensions": {"momentum": {"mode": "any", "conditions": ["macd_turn_up"]}},
         "required_dimensions": ["momentum"], "weights": {"momentum": 1.0}, "min_score": 0.5,
         "exit": {"mode": "any", "conditions": ["macd_bear"]}},
        {"cash": 100000, "stop_loss_pct": 0.02, "take_profit": 0.05},
    )
    store.save_fusion_strategy(
        "fusion_test", "融合测试", "第二版本",
        {"dimensions": {"trend": ["ma20_above"]},
         "required_dimensions": ["trend"], "weights": {"trend": 1.0}, "min_score": 0.6},
        {"cash": 120000, "stop_loss_pct": 0.015, "take_profit": 0.06},
    )
    repo = SQLiteStrategyRepository(migration_env)
    suites = SQLiteSuiteRepository(migration_env)
    manifest = MigrationManifest(migration_env)

    first = import_v1_fusion_versions_native(repo, suites, manifest=manifest)
    assert first["source_count"] == 2
    assert first["migrated_count"] == 2
    assert first["acceptance"] is False
    assert all(not row["execution_enabled"] for row in first["results"])

    for row in first["results"]:
        assert set(row["targets"]["assets"]) == {"selection", "buy", "sell", "risk"}
        suite = suites.get_version(row["targets"]["suite_id"], row["targets"]["suite_version"])
        assert set(suite["bindings"]) == {"selection", "buy", "sell", "risk"}
        for kind, ref in suite["bindings"].items():
            asset = repo.get_version(ref["asset_id"], ref["version"])
            contract = asset["metadata"]["native_contract"]
            assert contract["source"]["version"] == row["version"]
            assert contract["parity"]["status"] == "not_proven"
            assert contract["execution_gate"]["status"] == "blocked_until_native_evaluator"
            assert asset["metadata"]["migration_status"] == "blocked_until_native_evaluator"
        ledger = manifest.get("fusion_strategy_version", row["strategy_id"], row["version"])
        assert ledger["status"] == "imported_blocked"
        assert ledger["source_digest"] == row["source_digest"]

    second = import_v1_fusion_versions_native(repo, suites, manifest=manifest)
    assert second["source_count"] == 2
    assert second["migrated_count"] == 2
    assert sum(x["created_asset_count"] for x in second["results"]) == 0
    assert len(repo.list_assets(limit=500)) == 8
    assert len(suites.list_suites(limit=500)) == 2


def test_manifest_rejects_changed_immutable_source_digest(migration_env):
    manifest = MigrationManifest(migration_env)
    manifest.put("fusion_strategy_version", "fusion_test", 1, "digest-a",
                 {"assets": {}}, "imported_blocked", {})
    with pytest.raises(RuntimeError, match="source digest changed"):
        manifest.put("fusion_strategy_version", "fusion_test", 1, "digest-b",
                     {"assets": {}}, "imported_blocked", {})



def test_migrated_selection_placeholder_satisfies_native_schema_but_stays_unsupported():
    from backend.strategy_v2.application.v1_fusion_migration import _contracts
    from backend.strategy_v2.domain.strategy_contracts import validate_native_contract

    source = {
        "strategy_id": "fusion_schema", "version": 1, "name": "schema",
        "description": "", "config": {}, "execution": {},
    }
    contract = _contracts(source, "digest")["selection"]
    validated = validate_native_contract("selection", contract)
    assert validated["valid"] is True
    assert contract["migration_class"] == "unsupported_placeholder"
    assert contract["rule_mappings"][0]["status"] == "unsupported"
    assert contract["execution_gate"]["status"] == "blocked_until_native_evaluator"


def test_risk_stop_loss_clamp_is_explicit_and_source_value_is_preserved():
    from backend.strategy_v2.application.v1_fusion_migration import _contracts
    from backend.strategy_v2.domain.strategy_contracts import validate_native_contract

    source = {
        "strategy_id": "fusion_risk", "version": 1, "name": "risk",
        "description": "", "config": {},
        "execution": {"stop_loss_pct": 0.05},
    }
    contract = _contracts(source, "digest")["risk"]
    validate_native_contract("risk", contract)
    mapping = next(x for x in contract["rule_mappings"]
                   if x["source_path"] == "execution.stop_loss_pct")
    assert contract["limits"]["max_trade_loss_pct"] == 2.0
    assert mapping["status"] == "different"
    assert "钳制为 2%" in mapping["rationale"]
    assert contract["legacy_snapshot"]["execution"]["stop_loss_pct"] == 0.05
