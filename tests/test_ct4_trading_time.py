# -*- coding: utf-8 -*-
"""CT4：is_trading_time / last_trading_day 注入固定时间 + 节假日边界。

2026-10-01（周四）为合成节假日；2026-10-03/04 为周末。
"""
from datetime import datetime

from stock_analysis import store


def _inject_holidays(monkeypatch, holidays):
    monkeypatch.setattr(store, "_calendar_loaded", True)
    monkeypatch.setattr(store, "_calendar_holidays", set(holidays))


class TestIsTradingTime:
    def test_weekday_in_session(self, monkeypatch):
        _inject_holidays(monkeypatch, {"2026-10-01"})
        assert store.is_trading_time(datetime(2026, 10, 5, 10, 0)) is True      # 周一上午
        assert store.is_trading_time(datetime(2026, 10, 5, 13, 30)) is True     # 周一下午

    def test_session_boundaries(self, monkeypatch):
        _inject_holidays(monkeypatch, {"2026-10-01"})
        assert store.is_trading_time(datetime(2026, 10, 5, 9, 30)) is True
        assert store.is_trading_time(datetime(2026, 10, 5, 9, 29)) is False
        assert store.is_trading_time(datetime(2026, 10, 5, 11, 30)) is True
        assert store.is_trading_time(datetime(2026, 10, 5, 11, 31)) is False    # 午休
        assert store.is_trading_time(datetime(2026, 10, 5, 15, 0)) is True
        assert store.is_trading_time(datetime(2026, 10, 5, 15, 1)) is False

    def test_weekend_closed(self, monkeypatch):
        _inject_holidays(monkeypatch, set())
        assert store.is_trading_time(datetime(2026, 10, 3, 10, 0)) is False     # 周六
        assert store.is_trading_time(datetime(2026, 10, 4, 14, 0)) is False     # 周日

    def test_holiday_weekday_closed(self, monkeypatch):
        """节假日闸门的核心场景：周四 10:00 但当天休市 → 必须关闭。"""
        _inject_holidays(monkeypatch, {"2026-10-01"})
        assert store.is_trading_time(datetime(2026, 10, 1, 10, 0)) is False

    def test_no_calendar_weekday_fallback(self, monkeypatch):
        """日历加载失败时退化为仅周末判断：节假日周四按开市（与旧行为一致）。"""
        _inject_holidays(monkeypatch, set())   # loaded=True 但空表
        assert store.is_trading_time(datetime(2026, 10, 1, 10, 0)) is True


class TestLastTradingDay:
    def test_after_close_same_day(self, monkeypatch):
        _inject_holidays(monkeypatch, {"2026-10-01"})
        assert store.last_trading_day(datetime(2026, 10, 5, 16, 0)) == \
            datetime(2026, 10, 5).date()

    def test_before_close_falls_back(self, monkeypatch):
        _inject_holidays(monkeypatch, set())
        assert store.last_trading_day(datetime(2026, 10, 5, 9, 0)) == \
            datetime(2026, 10, 2).date()        # 周一开盘前 → 上周五

    def test_holiday_chain_skipped(self, monkeypatch):
        """10/1（周四）休市：10/1 盘中回溯到 9/30（周三）。"""
        _inject_holidays(monkeypatch, {"2026-10-01", "2026-10-02"})
        assert store.last_trading_day(datetime(2026, 10, 1, 10, 0)) == \
            datetime(2026, 9, 30).date()

    def test_holiday_then_weekend_chain(self, monkeypatch):
        """10/2（周五）休市 + 周末：10/3（周六）回溯到 9/30。"""
        _inject_holidays(monkeypatch, {"2026-10-01", "2026-10-02"})
        assert store.last_trading_day(datetime(2026, 10, 3, 12, 0)) == \
            datetime(2026, 9, 30).date()


class TestIsTradingDay:
    def test_weekend_always_closed(self, monkeypatch):
        _inject_holidays(monkeypatch, set())
        assert store.is_trading_day(datetime(2026, 10, 3).date()) is False

    def test_calendar_loaded_flag(self, monkeypatch):
        _inject_holidays(monkeypatch, set())
        assert store.is_calendar_loaded() is True
