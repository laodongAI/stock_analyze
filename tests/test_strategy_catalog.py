from stock_analysis import strategy_catalog


def test_catalog_exposes_research_and_fusion_definitions(monkeypatch):
    monkeypatch.setattr(
        "stock_analysis.store.list_fusion_strategies",
        lambda limit=200: [{
            "strategy_id": "bond_test",
            "version": 3,
            "name": "测试融合策略",
            "description": "只用于目录契约测试",
            "config": {"min_score": 0.6},
            "execution": {"cash": 10000},
            "updated_at": "2026-12-03T10:00:00",
        }],
    )

    result = strategy_catalog.list_strategy_catalog()

    assert result["contract_version"] == 1
    assert result["writable"] is False
    assert result["categories"]["research"] > 0
    assert result["categories"]["fusion"] == 1

    research = next(row for row in result["items"]
                    if row["source"] == "strategy_lab")
    assert research["lifecycle_status"] == "research"
    assert research["immutable"] is True
    assert "parameters" in research

    fusion = next(row for row in result["items"]
                  if row["strategy_id"] == "bond_test")
    assert fusion["version"] == 3
    assert fusion["config"] == {"min_score": 0.6}
    assert fusion["execution"] == {"cash": 10000}
    assert fusion["capabilities"]["paper"] is True


def test_catalog_filters_category(monkeypatch):
    monkeypatch.setattr(
        "stock_analysis.store.list_fusion_strategies",
        lambda limit=200: [],
    )

    result = strategy_catalog.list_strategy_catalog("research")

    assert result["total"] == len(result["items"])
    assert result["items"]
    assert all(row["category"] == "research" for row in result["items"])


def test_catalog_rejects_unknown_category():
    import pytest

    with pytest.raises(ValueError, match="category"):
        strategy_catalog.list_strategy_catalog("unknown")
