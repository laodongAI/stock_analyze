# -*- coding: utf-8 -*-
"""正股与指数图表分页入口回归测试。"""
import pandas as pd

from stock_analysis import data, bonds, store


def _minute_frame(count=105):
    times = pd.date_range("2026-11-27 09:30:00", periods=count, freq="5min")
    return pd.DataFrame({
        "datetime": times, "date": times.normalize(),
        "open": [100.0] * count, "high": [101.0] * count,
        "low": [99.0] * count, "close": [100.5] * count,
        "volume": [10.0] * count,
    })


def test_stock_initial_minute_page_is_bounded(monkeypatch):
    calls = []
    frame = _minute_frame()

    def fetch(symbol, period, page_limit=None):
        calls.append((symbol, period, page_limit))
        return frame.tail(page_limit).reset_index(drop=True)

    monkeypatch.setattr(data, "fetch_minute", fetch)
    page, has_more = data.fetch_stock_kline_initial_page("600000", "5", 100)

    assert calls == [("600000", "5", 101)]
    assert len(page) == 100
    assert has_more is True


def test_index_initial_minute_page_is_bounded(monkeypatch):
    calls = []
    frame = _minute_frame()

    def fetch(code, period, page_limit=None):
        calls.append((code, period, page_limit))
        return frame.tail(page_limit).reset_index(drop=True)

    monkeypatch.setattr(bonds, "fetch_index_minute", fetch)
    page, has_more = bonds.fetch_index_kline_initial_page("000001", "5", 100)

    assert calls == [("000001", "5", 101)]
    assert len(page) == 100
    assert has_more is True


def test_stock_history_page_uses_database_cursor(monkeypatch):
    frame = _minute_frame(4)
    calls = []

    def load(asset, code, period, before, limit, inclusive=False):
        calls.append((asset, code, period, before, limit, inclusive))
        return frame.tail(limit).reset_index(drop=True)

    monkeypatch.setattr(store, "load_minute_page", load)
    page, has_more = data.fetch_stock_kline_page(
        "600000", "5", pd.Timestamp("2026-11-27 09:50:00"), 2
    )

    assert calls == [("stock", "600000", "5", "2026-11-27 09:50:00", 3, False)]
    assert len(page) == 2
    assert has_more is True


def test_index_history_page_uses_database_cursor(monkeypatch):
    frame = _minute_frame(4)
    calls = []

    def load(asset, code, period, before, limit, inclusive=False):
        calls.append((asset, code, period, before, limit, inclusive))
        return frame.tail(limit).reset_index(drop=True)

    monkeypatch.setattr(store, "load_minute_page", load)
    page, has_more = bonds.fetch_index_kline_page(
        "000001", "5", pd.Timestamp("2026-11-27 09:50:00"), 2
    )

    assert calls == [("index", "000001", "5", "2026-11-27 09:50:00", 3, False)]
    assert len(page) == 2
    assert has_more is True
