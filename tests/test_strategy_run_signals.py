from __future__ import annotations

import sqlite3

import pandas as pd

from stock_analysis import strategy_run_ledger, strategy_run_signals


def test_signal_identity_is_idempotent_and_strategy_version_scoped(monkeypatch):
    conn = sqlite3.connect(":memory:")
    monkeypatch.setattr(strategy_run_signals.store, "connect", lambda: conn)
    monkeypatch.setattr(strategy_run_ledger.store, "connect", lambda: conn)
    strategy_run_ledger.ensure_schema()
    strategy_run_signals.ensure_schema()

    base = dict(run_id="run-a", code="110001", timeframe="5m",
                bar_timestamp="2026-12-08T10:05:00+08:00",
                strategy_version="combo@1|selection@2|buy@3|sell@4|risk@5",
                side="BUY", signal_type="buy1", reason="confirmed",
                indicators={"macd": {"dif": 0.1}})
    first = strategy_run_signals._persist_signal(conn, **base)
    duplicate = strategy_run_signals._persist_signal(conn, **base)
    new_version = strategy_run_signals._persist_signal(
        conn, **{**base, "strategy_version": "combo@2|selection@2|buy@3|sell@4|risk@5"})
    conn.commit()

    assert first is True
    assert duplicate is False
    assert new_version is True
    rows = strategy_run_signals.list_signals("run-a")
    assert len(rows) == 2
    assert len(strategy_run_ledger.list_events("run-a")) == 2
    conn.close()


def test_indicator_pair_requires_sufficient_complete_bars():
    short = pd.DataFrame([{"close": 100 + i, "high": 101 + i, "low": 99 + i}
                          for i in range(20)])
    assert strategy_run_signals._indicator_pair(short)["ready"] is False

    enough = pd.DataFrame([{"close": 100 + i * 0.1, "high": 101 + i * 0.1,
                            "low": 99 + i * 0.1} for i in range(50)])
    result = strategy_run_signals._indicator_pair(enough)
    assert result["ready"] is True
    assert "golden_cross" in result and "dead_cross" in result
