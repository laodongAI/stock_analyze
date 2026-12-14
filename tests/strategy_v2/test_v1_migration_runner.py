from __future__ import annotations

from stock_analysis import store
from backend.strategy_v2.application.v1_migration_runner import run_v1_migration_batch


def test_ordered_migration_runner_accounts_for_all_builtin_source_families(tmp_path, monkeypatch):
    old = getattr(store._local, "conn", None)
    if old is not None:
        old.close()
        delattr(store._local, "conn")
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "legacy.db"))
    target = str(tmp_path / "strategy-v2.db")
    monkeypatch.setenv("STRATEGY_V2_DB_PATH", target)

    result = run_v1_migration_batch(target)
    reconciliation = result["reconciliation"]
    assert reconciliation["all_sources_accounted"] is True
    assert reconciliation["missing_strategy_sources"] == []
    assert reconciliation["missing_history_records"] == 0
    assert reconciliation["expected_strategy_sources"] == 18
    assert reconciliation["manifested_strategy_sources"] == 18
    assert result["execution_enabled"] is False
    assert result["acceptance"] is False
    assert result["parity_status"] == "not_proven"

    target_inventory = result["v2_target_inventory_after"]["native_strategy_v2"]
    assert target_inventory["asset_count"] == 44
    assert target_inventory["suite_count"] == 11
    assert target_inventory["research_definition_count"] == 7
    assert target_inventory["manifest_count"] == 18

    conn = getattr(store._local, "conn", None)
    if conn is not None:
        conn.close()
        delattr(store._local, "conn")
