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



def test_catalog_includes_typed_domain_definitions_without_fake_capabilities(monkeypatch):
    monkeypatch.setattr("stock_analysis.store.list_fusion_strategies", lambda limit=200: [])
    monkeypatch.setattr(
        "stock_analysis.strategy_repository.list_latest_definitions",
        lambda limit=500: [{
            "strategy_id": "selection.momentum",
            "kind": "selection",
            "name": "动量选债",
            "description": "按量价动量筛选",
            "version": 2,
            "lifecycle": "approved",
            "snapshot": {"definition": {"target_count": 10, "factors": {"momentum": 0.7}}},
            "digest": "a" * 64,
            "created_at": "2026-12-03T10:00:00",
        }],
    )

    result = strategy_catalog.list_strategy_catalog()

    assert result["categories"]["domain"] == 1
    item = next(row for row in result["items"] if row["strategy_id"] == "selection.momentum")
    assert item["category"] == "domain"
    assert item["strategy_type"] == "selection"
    assert item["version"] == 2
    assert item["parameters"]["target_count"] == 10
    assert item["lifecycle_status"] == "approved"
    # Lifecycle evidence does not imply that a production executor is wired.
    assert item["capabilities"] == {"backtest": False, "event_study": False, "paper": False}


def test_catalog_can_filter_typed_domain_category(monkeypatch):
    monkeypatch.setattr("stock_analysis.store.list_fusion_strategies", lambda limit=200: [])
    monkeypatch.setattr(
        "stock_analysis.strategy_repository.list_latest_definitions",
        lambda limit=500: [{
            "strategy_id": "trade.rebound", "kind": "trading", "name": "超跌反弹",
            "description": "", "version": 1, "lifecycle": "research",
            "snapshot": {"definition": {"timeframe": "15m"}},
            "digest": "b" * 64, "created_at": "2026-12-03T10:00:00",
        }],
    )

    result = strategy_catalog.list_strategy_catalog("domain")

    assert result["total"] == 1
    assert result["items"][0]["strategy_id"] == "trade.rebound"
