"""静态回测标的池保存与历史成员快照。"""
import pytest
from stock_analysis import store


def test_static_backtest_pool_save_load_and_historical_snapshot():
    saved = store.save_backtest_universe_pool("测试组合池", ["110001", "123001"])
    assert saved["pool_type"] == "static"
    assert saved["codes"] == ["110001", "123001"]
    assert saved["snapshot_available"] is True

    loaded = store.get_backtest_universe_pool(saved["id"])
    assert loaded["codes"] == ["110001", "123001"]
    assert any(row["id"] == saved["id"] and row["count"] == 2
               for row in store.list_backtest_universe_pools())

    old = store.get_backtest_universe_pool(saved["id"], "2000-01-01")
    assert old["snapshot_available"] is False
    assert old["codes"] == []
    assert store.delete_backtest_universe_pool(saved["id"]) is True
    assert store.get_backtest_universe_pool(saved["id"]) is None


def test_static_backtest_pool_rejects_invalid_codes_and_duplicate_names():
    with pytest.raises(ValueError):
        store.save_backtest_universe_pool("非法池", ["11A001"])
    saved = store.save_backtest_universe_pool("唯一池", ["110001"])
    with pytest.raises(ValueError):
        store.save_backtest_universe_pool("唯一池", ["110002"])
    store.delete_backtest_universe_pool(saved["id"])
