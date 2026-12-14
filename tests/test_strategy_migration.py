from types import SimpleNamespace

import pytest

from stock_analysis import strategy_migration, strategy_set_presets


def test_v1_migration_builds_six_idempotent_draft_combinations(monkeypatch):
    created = []
    existing = {}

    monkeypatch.setattr(
        strategy_migration, "migrate_strategy_set_presets",
        lambda: {"created": 24, "total": 24, "assets": [], "approval_granted": False,
                 "paper_enabled": False},
    )

    class FakeRepository:
        @staticmethod
        def get_version(strategy_id, version=None):
            return existing.get((strategy_id, version))

        @staticmethod
        def create_four_part_combination_version(**kwargs):
            created.append(kwargs)
            record = {
                "strategy_id": kwargs["combination_id"], "version": kwargs["version"],
                "lifecycle": "draft",
                "snapshot": {"definition": {"refs": kwargs["refs"]}},
            }
            existing[(kwargs["combination_id"], kwargs["version"])] = record
            return record

    monkeypatch.setattr(strategy_migration, "strategy_set_presets", strategy_set_presets)
    monkeypatch.setitem(strategy_migration.__dict__, "_unused_test_marker", True)
    monkeypatch.setattr("stock_analysis.strategy_repository.get_version", FakeRepository.get_version)
    monkeypatch.setattr(
        "stock_analysis.strategy_repository.create_four_part_combination_version",
        FakeRepository.create_four_part_combination_version,
    )

    first = strategy_migration.migrate_strategy_sets_and_build_combinations()
    assert first["assets"]["total"] == 24
    assert first["combination_created"] == 6
    assert len(created) == 6
    assert first["approval_granted"] is False
    assert first["paper_enabled"] is False
    assert first["engine_started"] is False

    for item in created:
        assert set(item["refs"]) == {"selection", "buy", "sell", "risk"}
        base = item["combination_id"].removesuffix(".combo")
        assert item["refs"]["selection"] == {"strategy_id": f"{base}.selection", "version": 1}
        assert item["account"]["max_trade_loss_pct"] <= 2.0

    second = strategy_migration.migrate_strategy_sets_and_build_combinations()
    assert second["combination_created"] == 0
    assert len(created) == 6


def test_v1_migration_rejects_existing_combo_with_different_bindings(monkeypatch):
    monkeypatch.setattr(
        strategy_migration, "migrate_strategy_set_presets",
        lambda: {"created": 0, "total": 24, "assets": []},
    )
    first = strategy_set_presets.PRESETS[0]
    existing = {
        "snapshot": {"definition": {"refs": {"selection": {"strategy_id": "wrong", "version": 1}}}},
        "lifecycle": "draft",
    }
    monkeypatch.setattr("stock_analysis.strategy_repository.get_version",
                        lambda strategy_id, version=None: existing if strategy_id == f"{first.strategy_id}.combo" else None)
    with pytest.raises(ValueError, match="引用不一致"):
        strategy_migration.migrate_strategy_sets_and_build_combinations()
