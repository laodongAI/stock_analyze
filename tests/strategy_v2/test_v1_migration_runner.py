from __future__ import annotations

import sqlite3

from stock_analysis import store, strategy_repository
from stock_analysis.strategy_domain import StrategyKind, StrategyLifecycle, StrategyVersion
from backend.strategy_v2.application.v1_migration_runner import run_v1_migration_batch


def test_ordered_migration_runner_accounts_for_all_builtin_source_families(tmp_path, monkeypatch):
    old = getattr(store._local, "conn", None)
    if old is not None:
        old.close()
        delattr(store._local, "conn")
    source_path = str(tmp_path / "legacy.db")
    monkeypatch.setattr(store, "DB_PATH", source_path)
    # Migration readers must never create the source file or bootstrap its schema.
    sqlite3.connect(source_path).close()
    target = str(tmp_path / "strategy-v2.db")
    monkeypatch.setenv("STRATEGY_V2_DB_PATH", target)

    result = run_v1_migration_batch(target)
    reconciliation = result["reconciliation"]
    assert reconciliation["all_sources_accounted"] is True
    assert reconciliation["missing_strategy_sources"] == []
    assert reconciliation["missing_history_records"] == 0
    assert reconciliation["history_archive_verified"] is True
    assert reconciliation["history_archive_integrity"]["digest_mismatch_count"] == 0
    assert reconciliation["history_archive_integrity"]["orphan_link_count"] == 0
    assert reconciliation["history_archive_integrity"]["orphan_edge_count"] == 0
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



def test_archive_only_legacy_trading_kind_cannot_count_as_fully_migrated(tmp_path, monkeypatch):
    old = getattr(store._local, "conn", None)
    if old is not None:
        old.close()
        delattr(store._local, "conn")
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "legacy-trading.db"))
    target = str(tmp_path / "strategy-v2-trading.db")
    monkeypatch.setenv("STRATEGY_V2_DB_PATH", target)

    strategy_repository.create_version(
        StrategyVersion(
            strategy_id="legacy.trading",
            version=1,
            kind=StrategyKind.TRADING,
            lifecycle=StrategyLifecycle.RESEARCH,
            definition={"entry": {"mode": "legacy"}, "exit": {"mode": "legacy"}},
        ),
        "Legacy trading strategy",
    )

    result = run_v1_migration_batch(target)
    reconciliation = result["reconciliation"]
    assert reconciliation["expected_strategy_sources"] == 19
    assert reconciliation["missing_strategy_sources"] == []
    assert reconciliation["all_sources_accounted"] is False
    assert any(
        item["status"] == "archived_only_blocked"
        for item in reconciliation["unaccounted_strategy_statuses"]
    )
    assert reconciliation["all_historical_links_resolved"] is False

    conn = getattr(store._local, "conn", None)
    if conn is not None:
        conn.close()
        delattr(store._local, "conn")


def test_historical_reference_reconciliation_fails_closed_on_malformed_bindings():
    from backend.strategy_v2.application.v1_migration_runner import (
        _reconcile_historical_links,
    )

    result = _reconcile_historical_links({
        "results": [{
            "source_table": "rs_event",
            "source_key": "event-1",
            "strategy_links": [{"role": "unbound_record", "status": "archived_unbound"}],
            "invalid_json_reference_fields": [],
            "invalid_strategy_reference_fields": ["version"],
        }]
    })

    assert result["invalid_strategy_reference_field_count"] == 1
    assert result["by_source_table"]["rs_event"]["invalid_strategy_reference_fields"] == 1
    assert result["all_explicit_references_linked"] is False
