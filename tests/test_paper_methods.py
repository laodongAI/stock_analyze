import sqlite3

import pandas as pd
import pytest

from stock_analysis import fusion_live, paper_methods


def _memory_db(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    monkeypatch.setattr(fusion_live.store, "connect", lambda: conn)
    monkeypatch.setattr(fusion_live.store, "load_minute_page",
                        lambda *args, **kwargs: pd.DataFrame())
    fusion_live.ensure_schema()
    monkeypatch.setattr(fusion_live.store, "get_fusion_strategy", lambda sid, version: {
        "strategy_id": sid, "version": version, "name": sid,
        "execution": {"paper_quantity": 500},
    })
    return conn


def test_approved_methods_default_disabled_and_get_independent_accounts(monkeypatch):
    _memory_db(monkeypatch)
    fusion_live.approve_live_variant(
        "method-a", 1, "bull", "variant-a", "balanced", {"oos": True}, True, force=True,
    )
    fusion_live.approve_live_variant(
        "method-b", 2, "bull", "variant-b", "balanced", {"oos": True}, True, force=True,
    )
    listed = paper_methods.list_methods()
    assert len(listed["methods"]) == 2
    assert listed["enabled_count"] == 0
    assert all(not item["enabled"] for item in listed["methods"])
    saved = paper_methods.save_methods([
        {"strategy_id": "method-a", "strategy_version": 1, "enabled": True,
         "initial_cash": 200000, "max_position_quantity": 300},
        {"strategy_id": "method-b", "strategy_version": 2, "enabled": True,
         "initial_cash": 50000, "max_position_quantity": 200},
    ])
    assert saved["enabled_count"] == 2
    accounts = paper_methods.list_accounts()["accounts"]
    assert len(accounts) == 2
    assert {item["account_id"] for item in accounts} == {"method-a@1", "method-b@2"}
    assert {item["initial_cash"] for item in accounts} == {200000.0, 50000.0}


def test_method_config_rejects_quantity_above_strategy_limit(monkeypatch):
    _memory_db(monkeypatch)
    fusion_live.approve_live_variant(
        "method-limit", 1, "bull", "variant", "balanced", {"oos": True}, True, force=True,
    )
    with pytest.raises(ValueError, match="不超过策略配置"):
        paper_methods.save_methods([{
            "strategy_id": "method-limit", "strategy_version": 1,
            "enabled": True, "initial_cash": 100000,
            "max_position_quantity": 600,
        }])
