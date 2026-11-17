from datetime import datetime, timedelta

import pandas as pd
import pytest

from stock_analysis import fusion_live, fusion_paper_engine


def _install_memory_db(monkeypatch):
    import sqlite3
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(fusion_live.store, "connect", lambda: connection)
    fusion_live.ensure_schema()
    return connection


def test_scanner_generates_order_only_for_approved_strategy_and_is_single_pending(monkeypatch):
    conn = _install_memory_db(monkeypatch)
    fusion_live.approve_live_variant(
        "scanner-demo", 3, "bull", "approved-variant", "balanced",
        {"oos_positive_ratio": 0.8}, True,
    )
    monkeypatch.setattr(fusion_live.store, "get_fusion_strategy", lambda sid, ver: {
        "strategy_id": sid, "version": ver,
        "config": {"dimensions": {"trend": ["ma20_above"]}},
        "execution": {"paper_quantity": 10},
    })
    monkeypatch.setattr(fusion_paper_engine.bonds, "fetch_index_daily",
                        lambda code: pd.DataFrame({"date": pd.date_range("2026-01-01", periods=40),
                                                   "close": range(100, 140)}))
    monkeypatch.setattr(fusion_paper_engine.strategy_fusion, "classify_market_regimes",
                        lambda df: pd.DataFrame({"regime": ["bull"]}))
    monkeypatch.setattr(fusion_paper_engine.bonds, "fetch_bond_spot",
                        lambda: pd.DataFrame({"code": ["123456"], "amount": [5_000_000]}))
    monkeypatch.setattr(fusion_paper_engine.bonds, "fetch_bond_kline",
                        lambda code, period: pd.DataFrame({"datetime": pd.date_range(
                            datetime.now() - timedelta(minutes=80), periods=80, freq="min")}))
    def fake_signals(bars, config, stock_bars=None):
        signal_bars = pd.DataFrame({
            "datetime": [datetime.now() - timedelta(minutes=2)],
            "close": [100.0],
        })
        return {"bars": signal_bars, "entry": pd.Series([True]),
                "score": pd.Series([0.9])}
    monkeypatch.setattr(fusion_paper_engine.strategy_fusion, "build_fusion_signals", fake_signals)

    now = datetime.now()
    result = fusion_paper_engine.scan_approved_signals_once(now)
    assert result["market_regime"] == "bull"
    assert result["orders_created"] == 1
    assert conn.execute("SELECT COUNT(*) FROM fusion_paper_order").fetchone()[0] == 1
    # 仍有未过期委托时，同一策略同一转债不允许再生成第二笔委托。
    again = fusion_paper_engine.scan_approved_signals_once(now)
    assert again["orders_created"] == 0
    assert conn.execute("SELECT COUNT(*) FROM fusion_paper_order").fetchone()[0] == 1


def test_scanner_fails_closed_when_previous_completed_index_day_is_missing(monkeypatch):
    _install_memory_db(monkeypatch)
    fusion_live.approve_live_variant(
        "scanner-demo", 3, "bull", "approved-variant", "balanced",
        {"oos_positive_ratio": 0.8}, True,
    )
    monkeypatch.setattr(fusion_paper_engine.bonds, "fetch_index_daily",
                        lambda code: pd.DataFrame())
    result = fusion_paper_engine.scan_approved_signals_once(datetime.now())
    assert result["orders_created"] == 0
    assert "fail-closed" in result["reason"]




def _create_pending_order(monkeypatch, quantity=100):
    conn = _install_memory_db(monkeypatch)
    fusion_live.approve_live_variant(
        "matcher-demo", 1, "bull", "baseline", "balanced",
        {"oos": "passed"}, True,
    )
    local_tz = datetime.now().astimezone().tzinfo
    today = datetime.now().astimezone().date()
    signal_local = datetime.combine(today, datetime.min.time().replace(hour=10), tzinfo=local_tz)
    signal_utc = signal_local.astimezone(__import__("datetime").timezone.utc)
    expiry_utc = signal_utc + timedelta(minutes=3)
    order = fusion_live.enqueue_paper_order(
        "matcher-demo", 1, "123456", "bull", "baseline",
        signal_utc.isoformat(), expiry_utc.isoformat(), quantity,
    )
    return conn, today, signal_local, signal_utc, order


def test_matcher_records_unknown_volume_as_no_fill(monkeypatch):
    conn, today, signal_local, signal_utc, order = _create_pending_order(monkeypatch)
    bar_time = signal_local + timedelta(minutes=1)
    bars = pd.DataFrame({
        "datetime": [bar_time.replace(tzinfo=None)], "open": [100.0],
        "high": [101.0], "low": [99.0], "close": [100.0], "volume": [100.0],
        "volume_source": [None], "volume_unit": [None],
        "volume_mode": [None], "volume_period": [None],
    })
    monkeypatch.setattr(fusion_paper_engine.bonds, "fetch_bond_kline", lambda code, period: bars)
    result = fusion_paper_engine.match_pending_paper_orders_once(
        bar_time + timedelta(minutes=2))
    assert result["no_fills"] == 1
    assert conn.execute("SELECT COUNT(*) FROM fusion_paper_no_fill").fetchone()[0] == 1
    assert conn.execute("SELECT status FROM fusion_paper_order").fetchone()[0] == "pending"


def test_matcher_uses_next_completed_bar_and_participation_cap(monkeypatch):
    conn, today, signal_local, signal_utc, order = _create_pending_order(monkeypatch)
    conn.execute(
        "CREATE TABLE bond_profile(code TEXT PRIMARY KEY, listing_date TEXT, status TEXT)")
    conn.execute("INSERT INTO bond_profile VALUES('123456',?,'active')",
                 ((today - timedelta(days=30)).isoformat(),))
    conn.commit()
    bar_time = signal_local + timedelta(minutes=1)
    bars = pd.DataFrame({
        "datetime": [bar_time.replace(tzinfo=None)], "open": [100.0],
        "high": [101.0], "low": [99.0], "close": [100.0], "volume": [100.0],
        "volume_source": ["eastmoney_push2his"], "volume_unit": ["手"],
        "volume_mode": ["per_bar"], "volume_period": ["1"],
    })
    daily = pd.DataFrame({"date": [today - timedelta(days=1)], "close": [100.0]})
    monkeypatch.setattr(fusion_paper_engine.bonds, "fetch_bond_kline", lambda code, period: bars)
    monkeypatch.setattr(fusion_paper_engine.bonds, "fetch_bond_daily", lambda code: daily)
    result = fusion_paper_engine.match_pending_paper_orders_once(
        bar_time + timedelta(minutes=2))
    assert result["fills"] == 1
    position = fusion_live.list_paper_positions("matcher-demo")["positions"][0]
    assert position["quantity"] == 50
    assert position["entry_price"] == pytest.approx(100.05)
    assert position["entry_fee"] == pytest.approx(0.250125)
    assert conn.execute("SELECT status FROM fusion_paper_order").fetchone()[0] == "pending"


def test_no_fill_event_is_idempotent(monkeypatch):
    conn, today, signal_local, signal_utc, order = _create_pending_order(monkeypatch)
    bar_at = (signal_utc + timedelta(minutes=1)).isoformat()
    first = fusion_live.record_paper_no_fill(order["order_id"], bar_at, "halt")
    second = fusion_live.record_paper_no_fill(order["order_id"], bar_at, "halt")
    assert first["persisted"] is True
    assert second["persisted"] is False
    assert conn.execute("SELECT COUNT(*) FROM fusion_paper_event WHERE event_type='no_fill'").fetchone()[0] == 1


def test_paper_engine_start_stop_and_restart_are_idempotent(monkeypatch):
    monkeypatch.setattr(fusion_paper_engine.store, "is_trading_time", lambda: False)
    service = fusion_paper_engine.FusionPaperEngine(interval_seconds=30)
    assert service.start() is True
    assert service.start() is False
    assert service.status()["running"] is True
    assert service.stop(timeout=2) is True
    assert service.status()["running"] is False
    assert service.start() is True
    assert service.stop(timeout=2) is True
