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
        "execution": {"paper_quantity": 500, "stop_loss_pct": 0.02},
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



def test_two_versions_of_same_method_keep_separate_positions_and_cash_accounts(monkeypatch):
    conn = _memory_db(monkeypatch)
    for version in (1, 2):
        fusion_live.approve_live_variant(
            "same-method", version, "bull", f"variant-{version}", "balanced",
            {"oos": True}, True, force=True,
        )
        paper_methods.save_methods([{
            "strategy_id": "same-method", "strategy_version": version,
            "enabled": True, "initial_cash": 100000,
            "max_position_quantity": 300,
        }])
        now = __import__("datetime").datetime.now().astimezone()
        order = fusion_live.enqueue_paper_order(
            "same-method", version, "123001", "bull", f"variant-{version}",
            (now - __import__("datetime").timedelta(minutes=1)).isoformat(),
            (now + __import__("datetime").timedelta(minutes=3)).isoformat(), 10,
        )
        fusion_live.apply_paper_fill(
            order["order_id"], now.isoformat(), 100, 10,
            fee=0, slippage=0,
            volume_metadata={"source": "eastmoney_push2his", "unit": "手",
                             "mode": "per_bar", "period": "1"},
            bar_volume=100, max_participation=0.05, bar_period="1",
        )
    positions = fusion_live.list_paper_positions()["positions"]
    assert len([p for p in positions if p["code"] == "123001" and p["status"] == "open"]) == 2
    accounts = paper_methods.list_accounts()["accounts"]
    assert len([a for a in accounts if a["strategy_id"] == "same-method"]) == 2
    assert {a["strategy_version"] for a in accounts} == {1, 2}
