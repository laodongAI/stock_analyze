from __future__ import annotations

import pytest

from stock_analysis import store, strategy_set_store
from stock_analysis.paper_strategy_presets import PRESETS as PAPER_PRESETS
from stock_analysis.strategy_set_presets import PRESETS as STRATEGY_SET_PRESETS
from stock_analysis.strategy_domain import StrategyKind, StrategyLifecycle, StrategyVersion
from stock_analysis import strategy_repository
from backend.strategy_v2.application.v1_migration_audit import audit_v1_strategy_inventory
from backend.strategy_v2.application.v1_typed_strategy_migration import (
    import_v1_typed_strategy_versions_native,
)
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository


@pytest.fixture
def isolated_legacy_store(tmp_path, monkeypatch):
    old = getattr(store._local, "conn", None)
    if old is not None:
        old.close()
        delattr(store._local, "conn")
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "v1-inventory.db"))
    yield
    conn = getattr(store._local, "conn", None)
    if conn is not None:
        conn.close()
        delattr(store._local, "conn")


def test_audit_enumerates_all_source_families_and_separates_v2_tables(isolated_legacy_store):
    preset = STRATEGY_SET_PRESETS[0]
    strategy_set_store.save_version(preset, actor="test", reason="fixture")
    store.save_fusion_strategy(
        "fusion_fixture", "融合样本", "版本一",
        {"dimensions": {"trend": ["ma20_above"]}},
        {"cash": 100000, "stop_loss": 0.02},
    )
    store.save_fusion_strategy(
        "fusion_fixture", "融合样本", "版本二",
        {"dimensions": {"trend": ["ma20_above", "ma20_rising"]}},
        {"cash": 100000, "stop_loss": 0.02},
    )
    strategy_repository.create_version(
        StrategyVersion(
            strategy_id="v2_fixture", version=1, kind=StrategyKind.BUY,
            lifecycle=StrategyLifecycle.DRAFT, definition={"entry": {"mode": "native"}},
        ),
        "V2样本",
    )
    strategy_repository.register_validation_evidence(
        "evidence-fixture", "v2_fixture", 1, "backtest", "test_report", "report-001",
        {"passed": True, "metrics": {"trades": 1}},
    )

    conn = store.connect()
    conn.execute("""INSERT INTO selection_snapshot(
        snapshot_date,profile,capture_phase,captured_at,source_as_of,
        macro_json,weights_json,rows_json
    ) VALUES (?,?,?,?,?,?,?,?)""", (
        "2026-12-01", "legacy", "close", "2026-12-01 15:00:00",
        "2026-12-01 15:00:00", "{}", "{}", "[]",
    ))
    conn.commit()

    result = audit_v1_strategy_inventory()
    sources = result["source_inventory"]
    assert sources["strategy_set_store"]["record_count"] == 1
    assert sources["fusion_strategy_version"]["record_count"] == 2
    assert sources["fusion_strategy_version"]["strategy_ids"] == ["fusion_fixture"]
    assert all(item["source_digest"] for item in sources["fusion_strategy_version"]["records"])
    assert sources["paper_strategy_presets"]["record_count"] == len(PAPER_PRESETS)
    assert sources["strategy_lab"]["trade_count"] > 0
    assert sources["strategy_lab"]["event_count"] > 0
    assert sources["legacy_typed_strategy"]["definition_count"] == 1
    assert sources["legacy_typed_strategy"]["version_count"] == 1
    assert sources["legacy_typed_strategy"]["records"][0]["kind"] == "buy"
    assert sources["legacy_typed_strategy"]["records"][0]["lifecycle_event_count"] == 1
    assert sources["legacy_typed_strategy"]["records"][0]["validation_evidence_count"] == 1
    assert sources["legacy_typed_strategy"]["records"][0]["source_digest"]
    assert sources["history_and_references"]["table_counts"]["strategy_definition_version"] == 1
    assert all(item["source_digest"] and item["builder_id"] for item in sources["strategy_lab"]["records"])
    assert sources["history_and_references"]["table_counts"]["selection_snapshot"] == 1
    assert sources["history_and_references"]["table_schema"]["selection_snapshot"]["present"] is True
    assert sources["history_and_references"]["table_schema"]["selection_snapshot"]["primary_key"] == [
        "snapshot_date", "profile", "capture_phase"
    ]
    assert len(sources["history_and_references"]["record_digests"]["selection_snapshot"]) == 1
    assert sources["v2_selection_tables_not_v1_sources"]["strategy_combo_selection_run"] == 0
    assert result["v2_target_inventory"]["by_kind"]["buy"] == 1
    assert result["acceptance"]["all_v1_sources_migrated"] is False

    
def test_typed_strategy_import_preserves_all_native_versions_and_is_idempotent(
    isolated_legacy_store, tmp_path, monkeypatch
):
    monkeypatch.setenv("STRATEGY_V2_DB_PATH", str(tmp_path / "strategy-v2.db"))
    first = StrategyVersion(
        strategy_id="typed.buy", version=1, kind=StrategyKind.BUY,
        lifecycle=StrategyLifecycle.DRAFT, definition={"entry": {"mode": "first"}},
    )
    strategy_repository.create_version(first, "Typed Buy")
    second = StrategyVersion(
        strategy_id="typed.buy", version=2, kind=StrategyKind.BUY,
        lifecycle=StrategyLifecycle.RESEARCH,
        definition={"entry": {"mode": "second"}}, parent_version=1,
    )
    strategy_repository.create_version(second, "Typed Buy")
    strategy_repository.register_validation_evidence(
        "typed-evidence", "typed.buy", 2, "backtest", "test_report", "typed-run",
        {"passed": True, "metrics": {"trades": 2}},
    )

    result = import_v1_typed_strategy_versions_native()
    assert result["source_count"] == 2
    assert result["imported_count"] == 2
    assert result["archived_only_blocked_count"] == 0

    target = SQLiteStrategyRepository()
    assets = target.list_assets(strategy_type="buy", limit=100)
    asset = next(item for item in assets if target.get_version(
        item["asset_id"], int(item["latest_version"])
    )["metadata"].get("migration_asset_key") == "legacy_typed_strategy:typed.buy")
    versions = target.list_versions(asset["asset_id"])
    assert [item["version"] for item in versions] == [2, 1]
    assert versions[0]["metadata"]["source_exact_snapshot"]["validation_evidence"]
    assert versions[1]["metadata"]["source_version"] == 1

    repeated = import_v1_typed_strategy_versions_native()
    assert repeated["imported_count"] == 2
    assert len(target.list_versions(asset["asset_id"])) == 2

def test_migrate_four_role_combination_reuses_draft(isolated_legacy_store, tmp_path, monkeypatch):
    from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository
    from backend.strategy_v2.application.v1_typed_strategy_migration import import_v1_typed_strategy_versions_native

    db = str(tmp_path / "combination.db")
    monkeypatch.setenv("STRATEGY_V2_DB_PATH", db)
    refs = {}
    for role in ("selection", "buy", "sell", "risk"):
        sid = "typed." + role
        refs[role] = {"strategy_id": sid, "version": 1}
        strategy_repository.create_version(StrategyVersion(
            strategy_id=sid, version=1, kind=StrategyKind(role),
            lifecycle=StrategyLifecycle.DRAFT, definition={"role": role},
        ), sid)
    strategy_repository.create_version(StrategyVersion(
        strategy_id="combo", version=1, kind=StrategyKind.COMBINATION,
        lifecycle=StrategyLifecycle.DRAFT, definition={
            "refs": refs, "account": {"initial_cash": 123},
            **{role + "_strategy_id": ref["strategy_id"] for role, ref in refs.items()},
            **{role + "_version": ref["version"] for role, ref in refs.items()},
        },
    ), "Combo")
    for _ in range(2):
        result = import_v1_typed_strategy_versions_native(db)
        assert result["imported_count"] == 5
        assert result["execution_enabled"] is False
    suites = SQLiteSuiteRepository(db)
    rows = suites.list_suites()
    assert len(rows) == 1 and rows[0]["status"] == "draft"
    assert set(suites.get_version(rows[0]["suite_id"], 1)["bindings"]) == set(refs)
