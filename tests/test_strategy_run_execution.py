from __future__ import annotations

import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

from stock_analysis import strategy_run_execution as execution


def test_next_bar_is_strictly_after_signal_and_normalizes_timestamps():
    conn = sqlite3.connect(":memory:")
    conn.execute("""CREATE TABLE minute_bar(
        asset TEXT,code TEXT,period TEXT,dt TEXT,open REAL,high REAL,low REAL,
        close REAL,volume REAL,volume_source TEXT,volume_unit TEXT,
        volume_mode TEXT,volume_period TEXT)""")
    conn.executemany(
        "INSERT INTO minute_bar VALUES('bond','110001','5m',?,?,?,?,?,?,?,?,?,?)",
        [
            ("2026-12-08 10:05:00", 100, 101, 99, 100, 1000, "feed", "手", "bar", "5m"),
            ("2026-12-08 10:10:00", 101, 102, 100, 101, 1200, "feed", "手", "bar", "5m"),
        ],
    )
    row = execution._next_bar(conn, "110001", "2026-12-08T10:05:00+08:00")
    assert row is not None
    assert row[0] == "2026-12-08 10:10:00"
    conn.close()


def test_next_bar_never_returns_signal_bar_when_no_later_bar():
    conn = sqlite3.connect(":memory:")
    conn.execute("""CREATE TABLE minute_bar(
        asset TEXT,code TEXT,period TEXT,dt TEXT,open REAL,high REAL,low REAL,
        close REAL,volume REAL,volume_source TEXT,volume_unit TEXT,
        volume_mode TEXT,volume_period TEXT)""")
    conn.execute(
        "INSERT INTO minute_bar VALUES('bond','110001','5m',?,?,?,?,?,?,?,?,?,?)",
        ("2026-12-08 10:05:00", 100, 101, 99, 100, 1000, "feed", "手", "bar", "5m"),
    )
    assert execution._next_bar(conn, "110001", "2026-12-08T10:05:00+08:00") is None
    conn.close()


def test_mark_bar_attempt_advances_order_cursor(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.execute("""CREATE TABLE strategy_run_ledger_order(
        run_id TEXT,order_id TEXT,payload_json TEXT,updated_at TEXT)""")
    conn.execute("INSERT INTO strategy_run_ledger_order VALUES('r','o','{}','')")
    monkeypatch.setattr(execution.store, "connect", lambda: conn)
    payload = {"eligible_after_bar": "2026-12-08T10:05:00+08:00"}
    execution._mark_bar_attempt("r", "o", payload, "2026-12-08 10:10:00")
    saved = conn.execute(
        "SELECT payload_json FROM strategy_run_ledger_order WHERE run_id='r' AND order_id='o'"
    ).fetchone()[0]
    assert '"last_processed_bar":"2026-12-08 10:10:00"' in saved
    conn.close()


def test_order_metadata_schema_adds_signal_id(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.execute("""CREATE TABLE strategy_run_ledger_order(
        run_id TEXT,order_id TEXT,code TEXT,side TEXT,status TEXT,quantity INTEGER,
        filled INTEGER,signal_at TEXT,updated_at TEXT,payload_json TEXT,
        PRIMARY KEY(run_id,order_id))""")
    monkeypatch.setattr(execution.store, "connect", lambda: conn)
    monkeypatch.setattr(execution.strategy_run_ledger, "ensure_schema", lambda: None)
    execution.ensure_schema()
    columns = {row[1] for row in conn.execute(
        "PRAGMA table_info(strategy_run_ledger_order)").fetchall()}
    assert "signal_id" in columns
    conn.close()
