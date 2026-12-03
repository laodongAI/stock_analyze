import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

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



def test_entry_capacity_caps_position_by_single_name_and_two_percent_risk(monkeypatch):
    _memory_db(monkeypatch)
    account = {
        "initial_cash": 100000, "equity": 100000,
        "market_value": 0, "positions": [],
    }
    result = paper_methods.evaluate_entry_capacity(
        "risk-demo", 1, "123001", 100, 0, 500, account,
        stop_loss_pct=0.05, max_single_position_ratio=0.2,
        max_total_exposure=0.5, max_daily_loss_ratio=0.03,
        max_trade_risk_ratio=0.02,
    )
    assert result["allowed"] is True
    assert result["target_quantity"] == 200
    assert result["max_risk_target"] == 400
    assert result["max_single_target"] == 200


def test_entry_capacity_blocks_after_daily_loss_limit(monkeypatch):
    _memory_db(monkeypatch)
    today = fusion_live.store._exchange_local_datetime().date().isoformat()
    fusion_live.record_paper_event({
        "event_type": "exit", "code": "123001", "strategy_id": "risk-demo",
        "strategy_version": 1, "occurred_at": today + "T10:00:00+08:00",
        "market_regime": "bear", "pnl": -4000, "reason": "daily loss",
    })
    account = {"initial_cash": 100000, "equity": 100000,
               "market_value": 0, "positions": []}
    result = paper_methods.evaluate_entry_capacity(
        "risk-demo", 1, "123001", 100, 0, 100, account,
        stop_loss_pct=0.02, max_single_position_ratio=0.2,
        max_total_exposure=0.5, max_daily_loss_ratio=0.03,
        max_trade_risk_ratio=0.02,
    )
    assert result["allowed"] is False
    assert "日亏损保护" in result["reason"]



def test_entry_capacity_counts_pending_buy_reservations(monkeypatch):
    _memory_db(monkeypatch)
    result = paper_methods.evaluate_entry_capacity(
        "reserve-demo", 1, "123456", 100.0, 0, 500,
        {
            "equity": 100_000.0, "market_value": 0.0,
            "reserved_exposure": 40_000.0, "available_cash": 55_000.0,
            "initial_cash": 100_000.0, "stale_quote_count": 0,
            "positions": [],
        },
        stop_loss_pct=0.02, max_single_position_ratio=0.5,
        max_total_exposure=0.5, max_daily_loss_ratio=0.03,
        max_trade_risk_ratio=0.02,
    )
    assert result["allowed"] is True
    assert result["max_total_target"] == 100
    assert result["target_quantity"] == 100



def test_account_snapshot_reserves_pending_buy_cash_and_exposure(monkeypatch):
    _memory_db(monkeypatch)
    fusion_live.approve_live_variant(
        "reserve-account", 1, "bull", "variant", "balanced",
        {"oos": True}, True, force=True,
    )
    paper_methods.save_methods([{
        "strategy_id": "reserve-account", "strategy_version": 1,
        "enabled": True, "initial_cash": 100_000,
        "max_position_quantity": 500,
    }])
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    order = fusion_live.enqueue_paper_order(
        "reserve-account", 1, "123456", "bull", "variant",
        (now - timedelta(minutes=1)).isoformat(),
        (now + timedelta(minutes=3)).isoformat(), 100,
    )
    assert order["order_id"]
    monkeypatch.setattr(
        fusion_live.store, "load_minute_page",
        lambda *args, **kwargs: pd.DataFrame({
            "datetime": [now.replace(tzinfo=None)], "close": [100.0],
        }),
    )
    account = paper_methods.list_accounts()["accounts"][0]
    assert account["reserved_exposure"] == 10_000
    assert account["reserved_cash"] == pytest.approx(10_025)
    assert account["available_cash"] == pytest.approx(89_975)
    assert account["pending_buy_orders"] == 1
    assert account["stale_quote_count"] == 0
