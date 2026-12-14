from __future__ import annotations

import pytest

from stock_analysis import store, strategy_set_store
from stock_analysis.strategy_set_presets import PRESETS
from stock_analysis.strategy_domain import StrategyKind, StrategyLifecycle, StrategyVersion
from stock_analysis import strategy_repository
from backend.strategy_v2.application.v1_migration_audit import audit_v1_strategy_inventory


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


def test_audit_enumerates_real_v1_sources_and_does_not_mislabel_v2_repository(isolated_legacy_store):
    preset = PRESETS[0]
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
    # The typed strategy repository is the V2 destination, not a V1 source.
    strategy_repository.create_version(
        StrategyVersion(
            strategy_id="v2_fixture", version=1, kind=StrategyKind.BUY,
            lifecycle=StrategyLifecycle.DRAFT, definition={"entry": {"mode": "native"}},
        ),
        "V2样本",
    )
    conn = store.connect()
    conn.execute("CREATE TABLE selection_snapshot (snapshot_date TEXT, profile TEXT, capture_phase TEXT)")
    conn.execute("INSERT INTO selection_snapshot VALUES ('2026-12-01','legacy','close')")
    conn.commit()

    result = audit_v1_strategy_inventory()
    sources = result["source_inventory"]
    assert sources["strategy_set_store"]["version_count"] == 1
    assert sources["fusion_strategy_version"]["version_count"] == 2
    assert sources["fusion_strategy_version"]["strategy_ids"] == ["fusion_fixture"]
    assert sources["strategy_lab"]["strategy_count"] > 0
    assert sources["selection_history"]["tables"]["selection_snapshot"] == 1
    assert result["v2_target_inventory"]["by_kind"]["buy"] == 1
    assert result["acceptance"]["all_v1_sources_migrated"] is False
