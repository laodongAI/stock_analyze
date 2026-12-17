# -*- coding: utf-8 -*-
"""K线数据库 keyset 分页与周期聚合测试。"""
import sqlite3

import pandas as pd
import pytest

from stock_analysis import store
from stock_analysis.bonds import fetch_bond_kline_page


def test_minute_page_uses_primary_key_cursor_and_returns_only_requested_window():
    previous = getattr(store._local, "conn", None)
    conn = sqlite3.connect(":memory:")
    store._local.conn = conn
    try:
        conn.execute("""
            CREATE TABLE minute_bar(
              asset TEXT, code TEXT, period TEXT, dt TEXT,
              open REAL, high REAL, low REAL, close REAL, volume REAL,
              volume_source TEXT, volume_unit TEXT, volume_mode TEXT, volume_period TEXT,
              PRIMARY KEY(asset,code,period,dt))
        """)
        rows = [
            ("bond", "118062", "5", f"2026-11-27 09:{minute:02d}:00",
             100, 101, 99, 100.5, 10, "eastmoney_push2his", "手", "per_bar", "5")
            for minute in range(30, 60, 5)
        ]
        conn.executemany("INSERT INTO minute_bar VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        page = store.load_minute_page("bond", "118062", "5",
                                      "2026-11-27 09:55:00", limit=3)
        assert len(page) == 3
        assert page["datetime"].dt.strftime("%H:%M").tolist() == ["09:40", "09:45", "09:50"]
        plan = conn.execute(
            "EXPLAIN QUERY PLAN SELECT dt FROM minute_bar "
            "WHERE asset=? AND code=? AND period=? AND dt<? ORDER BY dt DESC LIMIT ?",
            ("bond", "118062", "5", "2026-11-27 09:55:00", 3)
        ).fetchall()
        assert any("PRIMARY KEY" in str(row).upper() or "SQLITE_AUTOINDEX" in str(row).upper()
                   for row in plan)
    finally:
        conn.close()
        if previous is None:
            try:
                del store._local.conn
            except AttributeError:
                pass
        else:
            store._local.conn = previous


def test_daily_page_uses_cursor_and_limit(monkeypatch):
    frame = pd.DataFrame({
        "date": pd.to_datetime(["2026-11-20", "2026-11-23", "2026-11-24", "2026-11-25"]),
        "open": [1, 2, 3, 4], "high": [2, 3, 4, 5], "low": [0, 1, 2, 3],
        "close": [1.5, 2.5, 3.5, 4.5], "volume": [10, 20, 30, 40],
    })
    calls = []
    def load(asset, code, before, limit):
        calls.append((asset, code, before, limit))
        return frame[frame["date"] < pd.Timestamp(before)].tail(limit).reset_index(drop=True)
    monkeypatch.setattr(store, "load_daily_page", load)
    page, has_more = fetch_bond_kline_page("118062", "daily",
                                           pd.Timestamp("2026-11-25"), 2)
    assert calls[0] == ("bond", "118062", "2026-11-25", 3)
    assert page["date"].dt.strftime("%Y-%m-%d").tolist() == ["2026-11-23", "2026-11-24"]
    assert has_more is True


def test_intraday_15m_page_merges_legacy_and_resampled_five_minute(monkeypatch):
    base = pd.DataFrame({
        "datetime": pd.to_datetime([
            "2026-11-27 09:35:00", "2026-11-27 09:40:00", "2026-11-27 09:45:00",
            "2026-11-27 09:50:00", "2026-11-27 09:55:00", "2026-11-27 10:00:00",
        ]),
        "open": [100, 101, 102, 103, 104, 105],
        "high": [101, 102, 103, 104, 105, 106],
        "low": [99, 100, 101, 102, 103, 104],
        "close": [100.5, 101.5, 102.5, 103.5, 104.5, 105.5],
        "volume": [1, 2, 3, 4, 5, 6],
        "date": pd.to_datetime(["2026-11-27"] * 6),
    })
    legacy = base.iloc[0:0].copy()
    calls = []
    def load(asset, code, period, before, limit, inclusive=False):
        calls.append((period, before, limit, inclusive))
        return base.copy() if period == "5" else legacy.copy()
    monkeypatch.setattr(store, "load_minute_page", load)
    page, has_more = fetch_bond_kline_page(
        "118062", "15", pd.Timestamp("2026-11-27 10:01:00"), 10)
    assert calls[0][0] == "15"
    assert calls[1][0] == "5" and calls[1][3] is True
    assert page["datetime"].dt.strftime("%H:%M").tolist() == ["09:45", "10:00"]
    assert page.iloc[0]["volume"] == 6
    assert page.iloc[1]["volume"] == 15
    assert has_more is False


def test_initial_bond_kline_page_uses_bounded_minute_sync(monkeypatch):
    from stock_analysis import bonds

    frame = pd.DataFrame({
        "datetime": pd.date_range("2026-11-27 09:30", periods=101, freq="5min"),
        "date": pd.to_datetime(["2026-11-27"] * 101),
        "open": [100.0] * 101, "high": [101.0] * 101, "low": [99.0] * 101,
        "close": [100.5] * 101, "volume": [10.0] * 101,
    })
    calls = []
    def sync(code, period, page_limit=None):
        calls.append((code, period, page_limit))
        return frame.copy()

    monkeypatch.setattr(bonds, "fetch_bond_minute", sync)
    page, has_more = bonds.fetch_bond_kline_initial_page("118062", "5", 100)

    assert calls == [("118062", "5", 101)]
    assert len(page) == 100
    assert has_more is True


def test_accumulate_minute_page_mode_never_loads_full_history(monkeypatch):
    from stock_analysis import data, store

    frame = pd.DataFrame({
        "datetime": pd.to_datetime([
            "2026-11-27 14:40:00", "2026-11-27 14:45:00",
            "2026-11-27 14:50:00", "2026-11-27 14:55:00",
            "2026-11-27 15:00:00",
        ]),
        "date": pd.to_datetime(["2026-11-27"] * 5),
        "open": [1.0] * 5, "high": [2.0] * 5, "low": [0.5] * 5,
        "close": [1.5] * 5, "volume": [10.0] * 5,
    })
    seen = []
    def page_loader(asset, code, period, before=None, limit=501, inclusive=False):
        seen.append((asset, code, period, limit))
        return frame.tail(limit).reset_index(drop=True)

    monkeypatch.setattr(store, "load_minute_page", page_loader)
    monkeypatch.setattr(store, "load_minute",
                        lambda *args: (_ for _ in ()).throw(AssertionError("full history read")))
    monkeypatch.setattr(store, "ttl", lambda name, seconds, fn: fn())
    monkeypatch.setattr(data, "_now", lambda: pd.Timestamp("2026-11-27 16:00:00"))
    monkeypatch.setattr(store, "is_trading_time", lambda now: False)
    monkeypatch.setattr(data._bar_schedule, "expected_last_bar",
                        lambda period, now, last_trading_day: pd.Timestamp("2026-11-27 15:00:00"))
    data._get_market_data_services(force=True)

    result = data.accumulate_minute(
        "bond", "118062", "5", lambda beg, end: pytest.fail("unexpected network sync"),
        page_limit=3,
    )

    assert len(result) == 3
    assert seen == [("bond", "118062", "5", 3)]


def test_page_sync_never_uses_full_history_fallback_for_large_gap(monkeypatch):
    from stock_analysis import data, store

    old = pd.DataFrame({
        "datetime": pd.to_datetime(["2026-01-05 15:00:00"]),
        "date": pd.to_datetime(["2026-01-05"]),
        "open": [1.0], "high": [2.0], "low": [0.5], "close": [1.5], "volume": [10.0],
    })
    latest = pd.DataFrame({
        "datetime": pd.to_datetime(["2026-11-27 14:55:00", "2026-11-27 15:00:00"]),
        "date": pd.to_datetime(["2026-11-27", "2026-11-27"]),
        "open": [1.0, 1.0], "high": [2.0, 2.0], "low": [0.5, 0.5],
        "close": [1.5, 1.5], "volume": [10.0, 10.0],
    })
    fetch_args = []
    reads = [old, latest]
    def page_loader(*args, **kwargs):
        return reads.pop(0)

    def fetch_window(beg, end):
        fetch_args.append((beg, end))
        return latest

    monkeypatch.setattr(store, "load_minute_page", page_loader)
    monkeypatch.setattr(store, "load_minute",
                        lambda *args: (_ for _ in ()).throw(AssertionError("full history read")))
    monkeypatch.setattr(store, "merge_minute", lambda *args, **kwargs: None)
    monkeypatch.setattr(store, "ttl", lambda name, seconds, fn: fn())
    monkeypatch.setattr(store, "is_trading_time", lambda now: True)
    monkeypatch.setattr(data, "_now", lambda: pd.Timestamp("2026-11-27 15:05:00"))
    monkeypatch.setattr(data._bar_schedule, "count_missing_bars", lambda *args, **kwargs: 99999)
    monkeypatch.setattr(data._bar_schedule, "initial_beg_date", lambda *args, **kwargs: "20261101")
    data._get_market_data_services(force=True)

    result = data.accumulate_minute("bond", "118062", "5", fetch_window, page_limit=2)

    assert fetch_args and fetch_args[0][0] == "20261101"
    assert fetch_args[0][0] != "0"
    assert len(result) == 2
