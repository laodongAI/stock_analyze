from __future__ import annotations

from dataclasses import asdict

import pytest
from datetime import datetime, timezone

from backend.strategy_v2.application.decision_runtime import DecisionContext, SignalType, StrategyRuntime
from backend.strategy_v2.application.v1_fusion_migration import MigrationManifest
from backend.strategy_v2.application.v1_native_migration import (
    MIGRATION_FEATURE,
    build_contract,
    build_contract_from_definition,
    import_v1_presets_native,
)
from backend.strategy_v2.domain.strategy_contracts import StrategyContractError, validate_native_contract
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository, content_hash
from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository
from stock_analysis.strategy_set_presets import PRESETS
from stock_analysis import strategy_set_store


def test_native_contracts_preserve_v1_rules_and_classify_unproven_semantics():
    preset = next(item for item in PRESETS if item.strategy_id == "rs_node_kdj")
    selection = build_contract(preset, "selection")
    buy = build_contract(preset, "buy")
    sell = build_contract(preset, "sell")
    risk = build_contract(preset, "risk")
    buy_v2 = build_contract(preset, "buy", source_version=2)
    assert buy_v2["source"]["version"] == 2
    assert validate_native_contract("buy", buy_v2)["valid"] is True

    assert selection["target_count"] == 10
    assert selection["legacy_pool_size"] == preset.selection.pool_size
    assert sum(item["weight"] for item in selection["score_factors"]) == pytest.approx(
        sum(preset.selection.weights.values())
    )
    assert buy["parameters"] == preset.rules.to_dict()
    assert buy["phases"] == list(preset.rules.entry_phases)
    assert sell["parameters"] == preset.rules.to_dict()
    assert risk["account"] == asdict(preset.account)
    assert all(item["status"] != "exact" for item in buy["rule_mappings"])
    assert buy["parity"]["status"] == "not_proven"
    assert buy["execution_gate"]["status"] == "blocked_until_native_evaluator"
    assert any(item["status"] == "unsupported" for item in buy["rule_mappings"])
    assert validate_native_contract("selection", selection)["valid"] is True
    assert validate_native_contract("buy", buy)["parity_status"] == "not_proven"
    assert "pd_pm_rebound_streak" not in buy["required_features"]
    assert "pd_late_selloff_streak" not in sell["required_features"]

    habit_definition = preset.to_definition()
    habit_definition["rules"]["entry_style"] = "intraday_habit"
    habit_buy = build_contract_from_definition(habit_definition, "buy")
    habit_sell = build_contract_from_definition(habit_definition, "sell")
    assert "pd_pm_rebound_streak" in habit_buy["required_features"]
    assert "pd_late_selloff_streak" in habit_sell["required_features"]
    invalid_selection = {**selection, "target_count": 8}
    try:
        validate_native_contract("selection", invalid_selection)
    except StrategyContractError as exc:
        assert "10" in str(exc)
    else:
        raise AssertionError("non-top-10 native selection contract must be rejected")


def test_native_import_creates_24_assets_six_exactly_bound_research_suites_and_is_idempotent(tmp_path):
    database = str(tmp_path / "strategy_v2.db")
    strategies = SQLiteStrategyRepository(database)
    suites = SQLiteSuiteRepository(database)

    first = import_v1_presets_native(strategies, suites, include_saved_versions=False)
    assert first["asset_count"] == 24
    assert first["suite_count"] == 6
    assert first["approval_granted"] is False
    assert first["paper_enabled"] is False
    assert first["engine_started"] is False
    assert first["execution_status"] == "blocked_until_native_evaluator"

    for item in first["assets"]:
        version = strategies.get_version(item["asset_id"], item["version"])
        assert version["expression"] == {"type": "feature", "key": MIGRATION_FEATURE}
        assert version["metadata"]["migration_status"] == "blocked_until_native_evaluator"
        assert version["metadata"]["native_contract"]["parity"]["status"] == "not_proven"
        contract_dependencies = version["dependencies"]["contract_dependencies"]
        assert contract_dependencies["required_features"] == version["metadata"]["native_contract"].get("required_features", [])
        assert contract_dependencies["required_timeframes"] == version["metadata"]["native_contract"].get("required_timeframes", [])

    for item in first["suites"]:
        suite = suites.get_version(item["suite_id"], item["suite_version"])
        assert set(suite["bindings"]) == {"selection", "buy", "sell", "risk"}
        assert suite["bindings"] == item["bindings"]
        snapshot = suites.get_snapshot(item["research_snapshot_id"])
        assert snapshot["snapshot_type"] == "research"
        assert snapshot["approval_id"] is None

    first_suite = first["suites"][0]
    stamp = datetime(2026, 12, 14, 2, 0, tzinfo=timezone.utc)
    runtime = StrategyRuntime(strategies, suites)
    decision = runtime.evaluate(DecisionContext(
        run_id="migration-safety-test", snapshot_id=first_suite["research_snapshot_id"],
        symbol="123001", timeframe="5m", as_of=stamp, bar_timestamp=stamp,
        closed_bar=True,
        features={"__meta__": {
            "closed_bar": True, "fresh": True, "validity": "valid",
            "warmup_complete": True, "source": "fixture", "source_revision": "fixture-r1",
            "price_basis": "raw", "timeframe": "5m", "bar_timestamp": stamp.isoformat(),
            "as_of": stamp.isoformat(), "feature_validity": {},
        }},
        position_quantity=0, available_cash=100000, execution_mode="backtest",
    ))
    assert decision.signal is SignalType.BLOCKED
    assert decision.reason_code == "NATIVE_CONTRACT_PARITY_NOT_PROVEN"

    second = import_v1_presets_native(strategies, suites, include_saved_versions=False)
    assert second["asset_count"] == 24
    assert second["suite_count"] == 6
    assert all(item["created"] is False for item in second["assets"])
    assert all(item["created"] is False for item in second["suites"])
    assert [item["research_snapshot_id"] for item in first["suites"]] == [
        item["research_snapshot_id"] for item in second["suites"]
    ]


def test_native_import_includes_every_saved_strategy_set_version(tmp_path, monkeypatch):
    database = str(tmp_path / "strategy_v2_versions.db")
    strategies = SQLiteStrategyRepository(database)
    suites = SQLiteSuiteRepository(database)
    preset = PRESETS[0]
    from stock_analysis import store
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "legacy.db"))
    import threading
    monkeypatch.setattr(store, "_local", threading.local())
    for _ in range(2):
        strategy_set_store.save_version(preset, actor="test", reason="version fixture")
    result = import_v1_presets_native(strategies, suites)
    assert result["source_version_count"] == 7
    assert result["asset_count"] == 28
    assert result["suite_count"] == 7
    assert any(item["legacy_strategy_id"] == preset.strategy_id and item["legacy_version"] == 2
               for item in result["suites"])
    assert any(item["legacy_version"] == 2 and item["migration_key"].endswith(":buy")
               for item in result["assets"])


def test_strategy_set_store_versions_and_builtin_presets_are_manifested_or_aliased(tmp_path, monkeypatch):
    from stock_analysis import store
    old_conn = getattr(store._local, "conn", None)
    if old_conn is not None:
        old_conn.close()
        delattr(store._local, "conn")
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "legacy_strategy_set.db"))
    database = str(tmp_path / "strategy_v2_manifest.db")
    strategies = SQLiteStrategyRepository(database)
    suites = SQLiteSuiteRepository(database)
    manifest = MigrationManifest(database)
    preset = PRESETS[0]
    strategy_set_store.save_version(preset, actor="migration-test", reason="source inventory fixture")

    result = import_v1_presets_native(
        strategies, suites, include_saved_versions=True, manifest=manifest,
    )
    saved = manifest.get("strategy_set_store", preset.strategy_id, 1)
    builtin = manifest.get("strategy_set_presets", preset.strategy_id, 1)
    assert saved is not None and saved["status"] == "imported_blocked"
    assert saved["source_digest"] == content_hash(preset.to_definition())
    assert builtin is not None and builtin["status"] == "deduplicated_alias"
    assert builtin["targets"]["alias_of"]["source_family"] == "strategy_set_store"
    assert saved["targets"]["suite_id"] == builtin["targets"]["suite_id"]
    assert result["execution_status"] == "blocked_until_native_evaluator"
    conn = getattr(store._local, "conn", None)
    if conn is not None:
        conn.close()
        delattr(store._local, "conn")
