# -*- coding: utf-8 -*-
"""融合策略版本持久化测试：使用隔离SQLite，不读写用户数据。"""
import pytest

from stock_analysis import store


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    old = getattr(store._local, "conn", None)
    if old is not None:
        old.close()
        delattr(store._local, "conn")
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "fusion-test.db"))
    yield
    conn = getattr(store._local, "conn", None)
    if conn is not None:
        conn.close()
        delattr(store._local, "conn")


def test_fusion_strategy_versions_are_immutable_and_latest_is_listed(isolated_store):
    config_v1 = {"dimensions": {"trend": ["ma20_above"]}}
    execution = {"cash": 100000, "stop_loss": 0.02}
    first = store.save_fusion_strategy(
        "strategy_001", "趋势策略", "版本一", config_v1, execution)
    second = store.save_fusion_strategy(
        "strategy_001", "趋势策略", "版本二",
        {"dimensions": {"trend": ["ma20_above", "ma20_rising"]}}, execution)

    assert first["version"] == 1
    assert second["version"] == 2
    assert store.get_fusion_strategy("strategy_001", 1)["description"] == "版本一"
    assert store.get_fusion_strategy("strategy_001", 2)["description"] == "版本二"
    assert store.get_fusion_strategy("strategy_001")["version"] == 2
    listed = store.list_fusion_strategies()
    assert len(listed) == 1
    assert listed[0]["version"] == 2
    assert listed[0]["config"]["dimensions"]["trend"] == ["ma20_above", "ma20_rising"]


def test_get_fusion_strategy_returns_none_for_unknown_id(isolated_store):
    assert store.get_fusion_strategy("not-found") is None
