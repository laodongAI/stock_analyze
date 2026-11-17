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
