# -*- coding: utf-8 -*-
"""正股与指数图表分页入口回归测试。"""
import pandas as pd
import pytest

from stock_analysis import data, bonds, store



class _HistoryService:
    def __init__(self, asset, frame=None):
        self.asset = asset
        self.frame = frame

    def fetch_page(self, code, period, before, limit):
        if self.frame is not None:
            source = self.frame.tail(limit + 1).reset_index(drop=True)
        elif period in ("daily", "weekly"):
            source = store.load_daily_page(
                self.asset, code, before, limit + 1, False,
            )
        else:
            source_period = "5" if period in ("15", "30", "60") else period
            source_limit = (
                (int(period) // 5) * (limit + 3)
                if period in ("15", "30", "60") else limit + 1
            )
            source = store.load_minute_page(
                self.asset, code, source_period, before, source_limit, False,
            )
        return source.tail(limit).reset_index(drop=True), len(source) > limit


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
    monkeypatch.setattr(data, "_stock_kline_history_service", _HistoryService("stock", frame))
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
    monkeypatch.setattr(
        bonds, "get_market_kline_history_service",
        lambda asset: _HistoryService(asset, frame),
    )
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
    monkeypatch.setattr(data, "_stock_kline_history_service", _HistoryService("stock"))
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
    monkeypatch.setattr(
        bonds, "get_market_kline_history_service",
        lambda asset: _HistoryService(asset),
    )
    page, has_more = bonds.fetch_index_kline_page(
        "000001", "5", pd.Timestamp("2026-11-27 09:50:00"), 2
    )

    assert calls == [("index", "000001", "5", "2026-11-27 09:50:00", 3, False)]
    assert len(page) == 2
    assert has_more is True


def _daily_frame(count=20):
    dates = pd.date_range("2026-11-02", periods=count, freq="B")
    return pd.DataFrame({
        "date": dates, "open": [100.0] * count, "high": [101.0] * count,
        "low": [99.0] * count, "close": [100.5] * count,
        "volume": [10.0] * count,
    })


def _minute_frame_for_period(period, count):
    times = pd.date_range("2026-11-27 09:30:00", periods=count, freq="5min")
    return pd.DataFrame({
        "datetime": times, "date": times.normalize(),
        "open": [100.0] * count, "high": [101.0] * count,
        "low": [99.0] * count, "close": [100.5] * count,
        "volume": [10.0] * count,
    })


@pytest.mark.parametrize("asset,period", [
    ("bond", p) for p in ("1", "5", "15", "30", "60", "daily", "weekly")
] + [
    (asset, p) for asset in ("stock", "index")
    for p in ("1", "5", "15", "30", "60", "daily", "weekly")
])
def test_all_assets_and_periods_history_pages_are_bounded(monkeypatch, asset, period):
    """正股/指数/转债所有周期历史页只走 SQLite 有界游标读取。"""
    limit = 2
    calls = []
    daily = _daily_frame(20)
    minute_count = (int(period) // 5) * (limit + 3) if period.isdigit() else 0

    def load_daily(db_asset, code, before=None, limit=501, inclusive=False):
        calls.append(("daily", db_asset, before, limit, inclusive))
        return daily.copy()

    def load_minute(db_asset, code, db_period, before=None, limit=501, inclusive=False):
        calls.append(("minute", db_asset, db_period, before, limit, inclusive))
        if db_period == "5" and period in ("15", "30", "60"):
            return _minute_frame_for_period(period, minute_count)
        if db_period == period:
            if asset == "bond" and period in ("15", "30", "60"):
                return _minute_frame_for_period(period, 0)
            return _minute_frame_for_period(period, 3)
        return _minute_frame_for_period(period, 0)

    monkeypatch.setattr(store, "load_daily_page", load_daily)
    monkeypatch.setattr(store, "load_minute_page", load_minute)
    monkeypatch.setattr(data, "_stock_kline_history_service", _HistoryService("stock"))
    monkeypatch.setattr(
        bonds, "get_market_kline_history_service",
        lambda db_asset: _HistoryService(db_asset),
    )
    monkeypatch.setattr(store, "load_daily",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("full daily history read")))
    monkeypatch.setattr(store, "load_minute",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("full minute history read")))

    before = pd.Timestamp("2026-11-30 15:00:00")
    if asset == "bond":
        page, has_more = bonds.fetch_bond_kline_page("118062", period, before, limit)
    elif asset == "stock":
        page, has_more = data.fetch_stock_kline_page("600000", period, before, limit)
    else:
        page, has_more = bonds.fetch_index_kline_page("000001", period, before, limit)

    assert len(page) <= limit
    assert has_more is True
    assert calls
    assert all(call[0] in ("daily", "minute") for call in calls)
    assert all(isinstance(call[4], int) and 1 <= call[4] <= 5000 for call in calls if call[0] == "minute")
