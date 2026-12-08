from datetime import datetime
import sqlite3
from zoneinfo import ZoneInfo

import pytest

from stock_analysis import strategy_run_market as market


@pytest.fixture
def market_db(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
    CREATE TABLE market_tick(ts TEXT,code TEXT,price REAL,volume REAL,amount REAL);
    CREATE TABLE minute_bar(asset TEXT,code TEXT,period TEXT,dt TEXT,open REAL,high REAL,low REAL,close REAL,volume REAL);
    """)
    codes = [f"110{i:03d}" for i in range(10)]
    monkeypatch.setattr(market.strategy_run_lifecycle, "get_universe",
                        lambda run_id: [{"code": c} for c in codes])
    monkeypatch.setattr(market.store, "connect", lambda: conn)
    now = datetime(2026, 12, 8, 14, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    ts = "2026-12-08T13:59:30+08:00"
    for code in codes:
        conn.execute("INSERT INTO market_tick VALUES(?,?,?,?,?)", (ts, code, 100.0, 1000, 100000))
        conn.execute("INSERT INTO minute_bar VALUES(?,?,?,?,?,?,?,?,?)",
                     ("bond", code, "5m", "2026-12-08T13:55:00+08:00", 99, 101, 98, 100, 500))
    yield conn, codes, now
    conn.close()


def test_run_market_is_limited_to_frozen_universe_and_reports_fresh(market_db):
    conn, codes, now = market_db
    result = market.get_run_market("run-x", now=now)
    assert result["universe_count"] == 10
    assert result["fresh_count"] == 10
    assert result["market_ready"] is True
    assert [item["code"] for item in result["items"]] == codes
    assert len(result["items"][0]["bars_5m"]) == 1
    assert result["execution_connected"] is False


def test_run_market_fails_closed_when_tick_or_bar_is_stale(market_db):
    conn, codes, now = market_db
    conn.execute("DELETE FROM market_tick WHERE code=?", (codes[0],))
    conn.execute("DELETE FROM minute_bar WHERE code=?", (codes[1],))
    result = market.get_run_market("run-x", now=now)
    assert result["market_ready"] is False
    assert result["fresh_count"] == 8
    assert result["items"][0]["quote_fresh"] is False
    assert result["items"][1]["bar_fresh"] is False


def test_run_market_rejects_incomplete_universe(monkeypatch):
    monkeypatch.setattr(market.strategy_run_lifecycle, "get_universe", lambda run_id: [{"code": "110001"}])
    with pytest.raises(ValueError, match="恰好10只"):
        market.get_run_market("run-x")
