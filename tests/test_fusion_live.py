import sqlite3
import multiprocessing
import threading
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from stock_analysis import fusion_live


def _snapshot(**overrides):
    value = {
        "code": "123456", "as_of": datetime.now(timezone.utc).isoformat(),
        "price": 120.5, "volume": 50000, "amount": 8_000_000,
        "premium": 12.5, "remaining_scale": 5.0, "signal_score": 0.85,
        "market_regime": "bull", "strategy_id": "demo", "strategy_version": 2,
        "variant_key": "baseline",
    }
    value.update(overrides)
    return value


def _policy(**overrides):
    value = {
        "max_quote_age_seconds": 30, "min_volume": 1000, "min_amount": 1_000_000,
        "max_premium": 35, "min_remaining_scale": 1,
        "max_total_exposure": 0.6, "max_single_position": 0.1,
        "max_daily_loss": 0.03,
    }
    value.update(overrides)
    return value


def test_live_candidate_requires_approval_and_blocks_unknown_regime():
    result = fusion_live.evaluate_live_candidate(
        _snapshot(market_regime="unknown"),
        {"equity": 100000, "available_cash": 50000},
        _policy(), None,
    )
    assert result["allowed"] is False
    assert "市场状态未知，禁止新开仓" in result["reasons"]
    assert any("尚无通过样本外验证" in x for x in result["reasons"])


def test_live_candidate_sizes_position_only_when_all_risk_gates_passes():
    result = fusion_live.evaluate_live_candidate(
        _snapshot(), {"equity": 100000, "available_cash": 50000,
                      "exposure_ratio": 0.1, "daily_loss_ratio": 0.0},
        _policy(), {"approved": True, "variant_key": "baseline"},
    )
    assert result["allowed"] is True
    assert result["quantity"] > 0
    assert result["estimated_amount"] <= result["risk_budget"] + 1205


@pytest.mark.parametrize("snapshot,account,policy,approval,reason", [
    (_snapshot(amount=100), {"equity": 100000, "available_cash": 50000}, _policy(),
     {"approved": True}, "成交额不足"),
    (_snapshot(premium=50), {"equity": 100000, "available_cash": 50000}, _policy(),
     {"approved": True}, "转股溢价率过高"),
    (_snapshot(price_anomaly=True), {"equity": 100000, "available_cash": 50000}, _policy(),
     {"approved": True}, "价格异常标记"),
])
def test_live_risk_gates(snapshot, account, policy, approval, reason):
    result = fusion_live.evaluate_live_candidate(snapshot, account, policy, approval)
    assert result["allowed"] is False
    assert any(reason in item for item in result["reasons"])


def test_paper_event_is_append_only_and_summary(monkeypatch):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(fusion_live.store, "connect", lambda: connection)
    event = {
        "event_type": "exit", "code": "123456", "strategy_id": "demo",
        "strategy_version": 2, "occurred_at": datetime.now(timezone.utc).isoformat(),
        "market_regime": "bull", "price": 121, "quantity": 10,
        "amount": 1210, "pnl": 12.5,
    }
    result = fusion_live.record_paper_event(event)
    assert result["persisted"] is True
    summary = fusion_live.paper_summary("demo")
    assert summary["counts"]["exit"] == 1
    assert summary["pnl_by_event"]["exit"] == 12.5
    assert summary["today"]["exits"] == 1
    assert summary["today"]["realized_pnl"] == 12.5
    assert summary["today"]["date"] == fusion_live.store._exchange_local_datetime().date().isoformat()
    duplicate = fusion_live.record_paper_event({**event, "event_id": result["event_id"]})
    assert duplicate["persisted"] is False
    assert fusion_live.paper_summary("demo")["counts"]["exit"] == 1


def test_approval_is_explicit_and_version_scoped(monkeypatch):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(fusion_live.store, "connect", lambda: connection)
    approved = fusion_live.approve_live_variant(
        "demo", 2, "bull", "baseline", "balanced",
        {"positive_oos_ratio": 0.8}, True, force=True,
    )
    assert approved["approved"] is True
    row = connection.execute(
        "SELECT approved FROM fusion_live_approval WHERE strategy_id='demo' AND strategy_version=2"
    ).fetchone()
    assert row[0] == 1



def test_approved_variant_is_selected_only_for_exact_regime_and_version(monkeypatch):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(fusion_live.store, "connect", lambda: connection)
    fusion_live.approve_live_variant(
        "demo", 3, "bull", "trend_volume", "balanced",
        {"oos_positive_ratio": 0.75}, True, force=True,
    )
    selected = fusion_live.select_approved_variant("demo", 3, "bull")
    assert selected["variant_key"] == "trend_volume"
    assert fusion_live.select_approved_variant("demo", 2, "bull") is None
    assert fusion_live.select_approved_variant("demo", 3, "bear") is None


def test_paper_position_open_close_is_single_use_and_net_of_fees(monkeypatch):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(fusion_live.store, "connect", lambda: connection)
    now = datetime.now(timezone.utc).isoformat()
    fusion_live.approve_live_variant(
        "demo", 1, "bull", "baseline", "balanced", {"oos": "passed"}, True, force=True,
    )
    opened = fusion_live.open_paper_position(
        "demo", 1, "123456", "bull", "baseline", now, 100.0, 20, 2.0,
    )
    assert opened["status"] == "open"
    with pytest.raises(ValueError, match="已有未平仓"):
        fusion_live.open_paper_position(
            "demo", 1, "123456", "bull", "baseline", now, 100.0, 20, 2.0,
        )
    closed = fusion_live.close_paper_position(
        opened["position_id"], now, 105.0, 2.0, "止盈",
    )
    assert closed["realized_pnl"] == 96.0
    closed_position = fusion_live.list_paper_positions("demo")["positions"][0]
    assert closed_position["status"] == "closed"
    assert closed_position["exit_quantity"] == 20
    with pytest.raises(ValueError, match="不存在或已经平仓"):
        fusion_live.close_paper_position(opened["position_id"], now, 106.0)


def test_paper_position_rejects_non_lot_quantity(monkeypatch):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(fusion_live.store, "connect", lambda: connection)
    fusion_live.approve_live_variant(
        "demo", 1, "bull", "baseline", "balanced", {"oos": "passed"}, True, force=True,
    )
    with pytest.raises(ValueError, match="10张的整数倍"):
        fusion_live.open_paper_position(
            "demo", 1, "123456", "bull", "baseline",
            datetime.now(timezone.utc).isoformat(), 100, 15,
        )



def test_paper_open_cannot_bypass_approval_gate(monkeypatch):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(fusion_live.store, "connect", lambda: connection)
    with pytest.raises(ValueError, match="未获批准"):
        fusion_live.open_paper_position(
            "demo", 1, "123456", "bull", "baseline",
            datetime.now(timezone.utc).isoformat(), 100, 10,
        )


def test_paper_order_requires_approval_and_only_fills_after_signal(monkeypatch):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(fusion_live.store, "connect", lambda: connection)
    now = datetime.now(timezone.utc)
    signal_at = now.isoformat()
    expiry = (now.replace(year=now.year + 1)).isoformat()
    with pytest.raises(ValueError, match="未获批准"):
        fusion_live.enqueue_paper_order(
            "demo", 1, "123456", "bull", "baseline", signal_at, expiry, 20,
        )
    fusion_live.approve_live_variant(
        "demo", 1, "bull", "baseline", "balanced", {"oos": "passed"}, True, force=True,
    )
    order = fusion_live.enqueue_paper_order(
        "demo", 1, "123456", "bull", "baseline", signal_at, expiry, 20,
    )
    duplicate = fusion_live.enqueue_paper_order(
        "demo", 1, "123456", "bull", "baseline", signal_at, expiry, 20,
    )
    assert duplicate["order_id"] == order["order_id"]
    assert duplicate["idempotent_reuse"] is True
    with pytest.raises(ValueError, match="严格晚于信号bar"):
        fusion_live.apply_paper_fill(order["order_id"], signal_at, 100, 10,
            volume_metadata={"source":"eastmoney_push2his","unit":"手","mode":"per_bar","period":"1"},
            bar_volume=100)
    later = (now.replace(microsecond=0) + timedelta(minutes=1)).isoformat()
    partial = fusion_live.apply_paper_fill(order["order_id"], later, 100.2, 10, 1.0, 0.001,
        volume_metadata={"source":"eastmoney_push2his","unit":"手","mode":"per_bar","period":"1"},
        bar_volume=100)
    assert partial["status"] == "pending"
    assert partial["remaining_quantity"] == 10
    first_position = fusion_live.list_paper_positions("demo")["positions"][0]
    assert first_position["status"] == "open"
    assert first_position["quantity"] == 10
    complete = fusion_live.apply_paper_fill(order["order_id"], (datetime.fromisoformat(later) + timedelta(seconds=1)).isoformat(), 100.3, 10,
        volume_metadata={"source":"eastmoney_push2his","unit":"手","mode":"per_bar","period":"1"},
        bar_volume=100)
    assert complete["status"] == "filled"
    assert complete["filled_quantity"] == 20
    assert complete["position_id"] == partial["position_id"]
    position = fusion_live.list_paper_positions("demo")["positions"][0]
    assert position["quantity"] == 20
    assert position["entry_fee"] == 1.0
    assert position["entry_price"] == pytest.approx((100.2 * 1.001 + 100.3) / 2)
    with pytest.raises(ValueError, match="已完成"):
        fusion_live.apply_paper_fill(order["order_id"], (datetime.fromisoformat(later) + timedelta(seconds=2)).isoformat(), 100.4, 10,
            volume_metadata={"source":"eastmoney_push2his","unit":"手","mode":"per_bar","period":"1"},
            bar_volume=100)


def test_pending_buy_is_cancelled_when_approval_is_revoked_before_fill(monkeypatch):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(fusion_live.store, "connect", lambda: connection)
    now = datetime.now(timezone.utc) - timedelta(minutes=2)
    expiry = now + timedelta(minutes=10)
    fusion_live.approve_live_variant(
        "revoke-buy", 1, "bull", "baseline", "balanced", {}, True, force=True,
    )
    order = fusion_live.enqueue_paper_order(
        "revoke-buy", 1, "123456", "bull", "baseline",
        now.isoformat(), expiry.isoformat(), 10,
    )
    fusion_live.approve_live_variant(
        "revoke-buy", 1, "bull", "baseline", "balanced", {}, False,
    )
    with pytest.raises(ValueError, match="策略批准已撤销"):
        fusion_live.apply_paper_fill(
            order["order_id"], (now + timedelta(minutes=1)).isoformat(), 100, 10,
            volume_metadata={"source":"eastmoney_push2his","unit":"手","mode":"per_bar","period":"1"},
            bar_volume=100,
        )
    status = connection.execute(
        "SELECT status FROM fusion_paper_order WHERE order_id=?", (order["order_id"],)
    ).fetchone()[0]
    assert status == "cancelled"
    events = fusion_live.list_paper_order_events(order["order_id"])["events"]
    assert [event["event_type"] for event in events] == ["created", "approval_revoked"]


def test_paper_order_rejects_overfill_duplicate_bar_and_invalid_lots(monkeypatch):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(fusion_live.store, "connect", lambda: connection)
    now = datetime.now(timezone.utc)
    signal_at = now.isoformat()
    expiry = (now.replace(year=now.year + 1)).isoformat()
    fusion_live.approve_live_variant(
        "demo", 1, "bull", "baseline", "balanced", {"oos": "passed"}, True, force=True,
    )
    with pytest.raises(ValueError, match="整数倍"):
        fusion_live.enqueue_paper_order(
            "demo", 1, "123456", "bull", "baseline", signal_at, expiry, 15,
        )
    order = fusion_live.enqueue_paper_order(
        "demo", 1, "123456", "bull", "baseline", signal_at, expiry, 10,
    )
    later = (now + timedelta(minutes=1)).isoformat()
    fusion_live.apply_paper_fill(order["order_id"], later, 100, 10,
        volume_metadata={"source":"eastmoney_push2his","unit":"手","mode":"per_bar","period":"1"},
        bar_volume=100)
    with pytest.raises(ValueError, match="已完成"):
        fusion_live.apply_paper_fill(order["order_id"], later, 100, 10,
            volume_metadata={"source":"eastmoney_push2his","unit":"手","mode":"per_bar","period":"1"},
            bar_volume=100)



def test_paper_fill_rejects_unknown_volume_metadata_and_caps_participation(monkeypatch):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(fusion_live.store, "connect", lambda: connection)
    now = datetime.now(timezone.utc)
    signal_at = now.isoformat()
    expiry = (now.replace(year=now.year + 1)).isoformat()
    fusion_live.approve_live_variant(
        "demo", 1, "bull", "baseline", "balanced", {"oos": "passed"}, True, force=True,
    )
    order = fusion_live.enqueue_paper_order(
        "demo", 1, "123456", "bull", "baseline", signal_at, expiry, 100,
    )
    later = (now + timedelta(minutes=1)).isoformat()
    with pytest.raises(ValueError, match="成交量口径不可信"):
        fusion_live.apply_paper_fill(order["order_id"], later, 100, 100,
            volume_metadata=None, bar_volume=100)
    # 100手 × 5% = 5手，即50张；请求100张也只能成交50张。
    fill = fusion_live.apply_paper_fill(order["order_id"], later, 100, 100,
        volume_metadata={"source":"eastmoney_push2his","unit":"手","mode":"per_bar","period":"1"},
        bar_volume=100, max_participation=0.05)
    assert fill["fill_quantity"] == 50


def test_live_candidate_rejects_malformed_quote_timestamp():
    with pytest.raises(ValueError, match="ISO-8601时间戳"):
        fusion_live.evaluate_live_candidate(
            _snapshot(as_of="invalid"),
            {"equity": 100000, "available_cash": 50000},
            _policy(), {"approved": True},
        )


def test_paper_exit_order_partial_sell_allocates_cost_and_realizes_pnl(monkeypatch):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(fusion_live.store, "connect", lambda: connection)
    now = datetime.now(timezone.utc) - timedelta(minutes=5)
    signal_at = now.isoformat()
    expiry = (now + timedelta(minutes=10)).isoformat()
    fusion_live.approve_live_variant(
        "sell-demo", 2, "bull", "baseline", "balanced", {"oos": "passed"}, True, force=True,
    )
    buy = fusion_live.enqueue_paper_order(
        "sell-demo", 2, "123456", "bull", "baseline", signal_at, expiry, 20,
    )
    volume = {"source":"eastmoney_push2his","unit":"手","mode":"per_bar","period":"1"}
    entry = fusion_live.apply_paper_fill(
        buy["order_id"], (now + timedelta(minutes=1)).isoformat(), 100, 20,
        fee=2, volume_metadata=volume, bar_volume=100,
    )
    sell = fusion_live.enqueue_paper_exit_order(
        entry["position_id"], (now + timedelta(minutes=2)).isoformat(),
        (now + timedelta(minutes=10)).isoformat(), 20, "止盈触发",
    )
    assert sell["side"] == "SELL"
    duplicate_sell = fusion_live.enqueue_paper_exit_order(
        entry["position_id"], (now + timedelta(minutes=2)).isoformat(),
        (now + timedelta(minutes=10)).isoformat(), 20, "止盈触发",
    )
    assert duplicate_sell["order_id"] == sell["order_id"]
    assert duplicate_sell["idempotent_reuse"] is True
    with pytest.raises(ValueError, match="未被其他卖出委托占用"):
        fusion_live.enqueue_paper_exit_order(
            entry["position_id"], (now + timedelta(minutes=2, seconds=1)).isoformat(),
            (now + timedelta(minutes=10)).isoformat(), 10, "重复卖出",
        )
    first = fusion_live.apply_paper_exit_fill(
        sell["order_id"], (now + timedelta(minutes=3)).isoformat(), 102, 10,
        fee=1, slippage=0.001, volume_metadata=volume, bar_volume=100,
    )
    assert first["position_status"] == "open"
    assert first["remaining_position_quantity"] == 10
    assert first["realized_pnl"] == pytest.approx(16.98)
    position = connection.execute(
        "SELECT quantity,entry_fee,exit_quantity,exit_fee,realized_pnl,status "
        "FROM fusion_paper_position WHERE position_id=?", (entry["position_id"],)
    ).fetchone()
    assert position[0] == 10
    assert position[1] == pytest.approx(1)
    assert position[2] == 10
    assert position[3] == pytest.approx(1)
    assert position[4] == pytest.approx(16.98)
    assert position[5] == "open"
    quote_time = datetime.now(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None)
    monkeypatch.setattr(fusion_live.store, "load_minute_page", lambda *args, **kwargs: pd.DataFrame([{
        "datetime": quote_time, "close": 103.0,
    }]))
    monkeypatch.setattr(fusion_live.store, "get_fusion_strategy",
                        lambda *args: {"execution": {"stop_loss_pct": 0.02, "take_profit_pct": 0.05}})
    open_position = fusion_live.list_paper_positions()["positions"][0]
    assert open_position["quantity"] == 10
    assert open_position["exit_quantity"] == 10
    assert open_position["remaining_quantity"] == 10
    assert open_position["unrealized_pnl"] == pytest.approx(29.0)
    second = fusion_live.apply_paper_exit_fill(
        sell["order_id"], (now + timedelta(minutes=4)).isoformat(), 103, 10,
        fee=1, volume_metadata=volume, bar_volume=100,
    )
    assert second["position_status"] == "closed"
    assert second["remaining_position_quantity"] == 0
    closed = connection.execute(
        "SELECT status,exit_quantity,realized_pnl,exit_price FROM fusion_paper_position WHERE position_id=?",
        (entry["position_id"],)
    ).fetchone()
    assert closed[0] == "closed"
    assert closed[1] == 20
    assert closed[2] == pytest.approx(44.98)
    assert closed[3] == pytest.approx(102.449)
    assert connection.execute(
        "SELECT COUNT(*) FROM fusion_paper_event WHERE event_type='exit'"
    ).fetchone()[0] == 2


def test_paper_exit_fill_remains_allowed_after_strategy_approval_revocation(monkeypatch):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(fusion_live.store, "connect", lambda: connection)
    now = datetime.now(timezone.utc) - timedelta(minutes=5)
    expiry = (now + timedelta(minutes=10)).isoformat()
    fusion_live.approve_live_variant(
        "sell-revoke", 1, "bull", "baseline", "balanced", {}, True, force=True,
    )
    buy = fusion_live.enqueue_paper_order(
        "sell-revoke", 1, "123456", "bull", "baseline", now.isoformat(), expiry, 10,
    )
    volume = {"source":"eastmoney_push2his","unit":"手","mode":"per_bar","period":"1"}
    entry = fusion_live.apply_paper_fill(
        buy["order_id"], (now+timedelta(minutes=1)).isoformat(), 100, 10,
        volume_metadata=volume, bar_volume=100,
    )
    sell = fusion_live.enqueue_paper_exit_order(
        entry["position_id"], (now+timedelta(minutes=2)).isoformat(), expiry,
    )
    fusion_live.approve_live_variant(
        "sell-revoke", 1, "bull", "baseline", "balanced", {}, False,
    )
    result = fusion_live.apply_paper_exit_fill(
        sell["order_id"], (now+timedelta(minutes=3)).isoformat(), 101, 10,
        volume_metadata=volume, bar_volume=100,
    )
    assert result["status"] == "filled"
    closed = connection.execute(
        "SELECT status,exit_quantity FROM fusion_paper_position WHERE position_id=?",
        (entry["position_id"],),
    ).fetchone()
    assert closed[0] == "closed"
    assert closed[1] == 10
    trace = fusion_live.get_paper_order_trace(sell["order_id"])
    assert trace["audit_complete"] is True
    assert [event["event_type"] for event in trace["lifecycle_events"]] == ["created", "filled"]
    assert trace["position"]["status"] == "closed"


def test_schema_rebackfills_legacy_closed_positions_with_zero_exit_quantity(monkeypatch):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(fusion_live.store, "connect", lambda: connection)
    fusion_live.ensure_schema()
    connection.execute(
        """INSERT INTO fusion_paper_position
           (position_id,strategy_id,strategy_version,code,market_regime,variant_key,
            entry_at,entry_price,quantity,entry_fee,status,exit_at,exit_price,
            exit_fee,realized_pnl,exit_quantity)
           VALUES ('legacy','demo',1,'123456','bull','baseline','2026-01-01',100,
                   20,0,'closed','2026-01-02',101,0,20,0)"""
    )
    connection.commit()
    fusion_live.ensure_schema()
    row = connection.execute(
        "SELECT exit_quantity FROM fusion_paper_position WHERE position_id='legacy'"
    ).fetchone()
    assert row[0] == 20

def test_paper_positions_return_backend_stop_loss_risk_status(monkeypatch):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(fusion_live.store, "connect", lambda: connection)
    fusion_live.ensure_schema()
    now = datetime.now(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None)
    connection.execute(
        """INSERT INTO fusion_paper_position
           (position_id,strategy_id,strategy_version,code,market_regime,variant_key,
            entry_at,entry_price,quantity,entry_fee,status)
           VALUES ('risk-pos','risk-demo',1,'123456','bull','baseline',?,100,100,0,'open')""",
        (now.isoformat(),),
    )
    connection.commit()
    fusion_live.approve_live_variant(
        "risk-demo", 1, "bull", "baseline", "balanced", {"test": True}, True, force=True,
    )
    monkeypatch.setattr(fusion_live.store, "get_fusion_strategy",
                        lambda *args: {"execution": {"stop_loss_pct": 2.0, "take_profit_pct": 5.0}})
    monkeypatch.setattr(fusion_live.store, "load_minute_page", lambda *args, **kwargs: pd.DataFrame([{
        "datetime": now, "close": 97.5,
    }]))

    result = fusion_live.list_paper_positions()
    position = result["positions"][0]
    assert position["risk_level"] == "stop_triggered"
    assert position["stop_loss_price"] == 98.0
    assert position["take_profit_price"] == 105.0
    assert position["risk_message"] == "浮亏已达到策略止损阈值"

def test_same_bond_can_be_open_in_distinct_strategy_versions(monkeypatch):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(fusion_live.store, "connect", lambda: connection)
    now = datetime.now(timezone.utc).isoformat()
    for version in (1, 2):
        fusion_live.approve_live_variant(
            "demo", version, "bull", "baseline", "balanced",
            {"oos": "passed"}, True, force=True,
        )
    first = fusion_live.open_paper_position(
        "demo", 1, "123456", "bull", "baseline", now, 100.0, 20,
    )
    second = fusion_live.open_paper_position(
        "demo", 2, "123456", "bull", "baseline", now, 100.0, 20,
    )
    assert first["position_id"] != second["position_id"]
    with pytest.raises(ValueError, match="该策略版本下该转债已有"):
        fusion_live.open_paper_position(
            "demo", 1, "123456", "bull", "baseline", now, 100.0, 20,
        )

def test_schema_upgrades_legacy_position_index_atomically(monkeypatch):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(fusion_live.store, "connect", lambda: connection)
    fusion_live.ensure_schema()
    connection.execute("DROP INDEX uq_fusion_paper_open_position")
    connection.execute("""CREATE UNIQUE INDEX uq_fusion_paper_open_position
        ON fusion_paper_position(strategy_id,code) WHERE status='open'""")
    connection.commit()

    fusion_live.ensure_schema()
    index_sql = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND name='uq_fusion_paper_open_position'"
    ).fetchone()[0]
    assert "strategy_version" in index_sql
    # The next startup is a no-op migration, not a repeated DROP/CREATE.
    fusion_live.ensure_schema()
    assert connection.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND name='uq_fusion_paper_open_position'"
    ).fetchone()[0] == index_sql
    connection.close()


def test_schema_index_upgrade_rolls_back_drop_when_recreation_fails(monkeypatch):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(fusion_live.store, "connect", lambda: connection)
    fusion_live.ensure_schema()
    connection.execute("DROP INDEX uq_fusion_paper_open_position")
    connection.execute("""CREATE UNIQUE INDEX uq_fusion_paper_open_position
        ON fusion_paper_position(strategy_id,code) WHERE status='open'""")
    connection.commit()

    def deny_target_index(action, arg1, arg2, database, trigger):
        if action == sqlite3.SQLITE_CREATE_INDEX and arg1 == "uq_fusion_paper_open_position":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    connection.set_authorizer(deny_target_index)
    with pytest.raises(sqlite3.DatabaseError):
        fusion_live.ensure_schema()
    connection.set_authorizer(None)

    index_sql = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND name='uq_fusion_paper_open_position'"
    ).fetchone()[0]
    assert "strategy_version" not in index_sql
    connection.close()


def test_schema_upgrades_legacy_tables_with_missing_forward_columns(monkeypatch):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(fusion_live.store, "connect", lambda: connection)
    connection.executescript("""
        CREATE TABLE fusion_paper_position(
            position_id TEXT PRIMARY KEY, strategy_id TEXT NOT NULL,
            strategy_version INTEGER NOT NULL, code TEXT NOT NULL,
            market_regime TEXT NOT NULL, variant_key TEXT NOT NULL,
            entry_at TEXT NOT NULL, entry_price REAL NOT NULL, quantity INTEGER NOT NULL,
            entry_fee REAL NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'open',
            exit_at TEXT, exit_price REAL, exit_fee REAL, realized_pnl REAL
        );
        CREATE UNIQUE INDEX uq_fusion_paper_open_position
            ON fusion_paper_position(strategy_id,code) WHERE status='open';
        CREATE TABLE fusion_paper_order(
            order_id TEXT PRIMARY KEY, strategy_id TEXT NOT NULL,
            strategy_version INTEGER NOT NULL, code TEXT NOT NULL,
            market_regime TEXT NOT NULL, variant_key TEXT NOT NULL,
            signal_at TEXT NOT NULL, expires_at TEXT NOT NULL,
            requested_quantity INTEGER NOT NULL, filled_quantity INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE fusion_manual_order(
            order_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, code TEXT NOT NULL,
            side TEXT NOT NULL, order_type TEXT NOT NULL DEFAULT 'LIMIT',
            limit_price REAL NOT NULL, requested_quantity INTEGER NOT NULL,
            filled_quantity INTEGER NOT NULL DEFAULT 0, reserved_cash REAL NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'pending', signal_at TEXT NOT NULL,
            expires_at TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        INSERT INTO fusion_paper_position
            (position_id,strategy_id,strategy_version,code,market_regime,variant_key,
             entry_at,entry_price,quantity,entry_fee,status,exit_at,exit_price,exit_fee,realized_pnl)
            VALUES('legacy-position','legacy-strategy',1,'123456','bull','baseline',
                   '2026-01-01',100,20,0,'closed','2026-01-02',101,0,20);
        INSERT INTO fusion_paper_order
            (order_id,strategy_id,strategy_version,code,market_regime,variant_key,
             signal_at,expires_at,requested_quantity,filled_quantity,status,created_at,updated_at)
            VALUES('legacy-paper-order','legacy-strategy',1,'123456','bull','baseline',
                   '2026-01-01','2026-01-02',20,0,'pending','2026-01-01','2026-01-01');
        INSERT INTO fusion_manual_order
            (order_id,account_id,code,side,limit_price,requested_quantity,
             status,signal_at,expires_at,created_at,updated_at)
            VALUES('legacy-manual-order','legacy-account','123456','BUY',100,10,
                   'pending','2026-01-01','2026-01-02','2026-01-01','2026-01-01');
    """)
    connection.commit()

    fusion_live.ensure_schema()

    def columns(table):
        return {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}

    assert {"exit_quantity"} <= columns("fusion_paper_position")
    assert {"position_id", "signal_key", "side"} <= columns("fusion_paper_order")
    assert {"reserved_quantity", "stop_price", "risk_amount", "risk_pct"} <= columns("fusion_manual_order")
    assert connection.execute(
        "SELECT exit_quantity FROM fusion_paper_position WHERE position_id='legacy-position'"
    ).fetchone()[0] == 20
    assert tuple(connection.execute(
        "SELECT position_id,signal_key,side FROM fusion_paper_order WHERE order_id='legacy-paper-order'"
    ).fetchone()) == (None, None, "BUY")
    assert tuple(connection.execute(
        "SELECT reserved_quantity,stop_price,risk_amount,risk_pct "
        "FROM fusion_manual_order WHERE order_id='legacy-manual-order'"
    ).fetchone()) == (0, None, None, None)
    index_sql = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND name='uq_fusion_paper_open_position'"
    ).fetchone()[0]
    assert "strategy_version" in index_sql
    connection.close()


def _fusion_schema_init_worker(db_path, result_queue):
    from stock_analysis import store as child_store
    from stock_analysis import fusion_live as child_fusion_live

    child_store.DB_PATH = db_path
    child_store._local = threading.local()
    try:
        child_fusion_live.ensure_schema()
        connection = child_store.connect()
        columns = {
            row[1] for row in connection.execute(
                "PRAGMA table_info(fusion_paper_position)"
            ).fetchall()
        }
        result_queue.put(("ok", "exit_quantity" in columns))
    except Exception as exc:
        result_queue.put(("error", type(exc).__name__, str(exc)[:300]))


def test_fusion_live_schema_initialization_is_safe_across_workers(tmp_path):
    db_path = str(tmp_path / "fusion-workers.sqlite")
    context = multiprocessing.get_context("spawn")
    result_queue = context.Queue()
    workers = [
        context.Process(target=_fusion_schema_init_worker, args=(db_path, result_queue))
        for _ in range(6)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(60)
        assert not worker.is_alive(), "fusion schema worker timed out"
        assert worker.exitcode == 0
    results = [result_queue.get(timeout=5) for _ in workers]
    assert all(result[0] == "ok" and result[1] is True for result in results), results
    with sqlite3.connect(db_path) as connection:
        columns = {row[1] for row in connection.execute(
            "PRAGMA table_info(fusion_paper_position)"
        ).fetchall()}
        assert "exit_quantity" in columns
        index_sql = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND name='uq_fusion_paper_open_position'"
        ).fetchone()[0]
        assert "strategy_version" in index_sql
