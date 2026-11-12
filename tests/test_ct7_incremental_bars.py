# -*- coding: utf-8 -*-
"""CT7：分钟线增量补缺——bar网格口径、缺口精确计数、首拉窗口、累计取数各分支。

回归的真实缺陷：盘外只比"最后一根的日期 >= 最近交易日"就判定完整，
导致当天只沉淀到 09:40 时永久丢掉 09:45~15:00（线上指数/转债均出现过）。
"""
from dataclasses import replace

import pandas as pd
import pytest

from stock_analysis import config, data, store


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    """清空分钟沉淀与两级缓存：用例之间零状态泄漏，且绝不走 Redis/网络。"""
    store._ttl_cache.clear()
    with store.connect() as c:
        c.execute("DELETE FROM minute_bar")
        c.commit()
    monkeypatch.setattr(store._cache, "cache_get", lambda key: store._cache.MISS)
    monkeypatch.setattr(store._cache, "cache_set", lambda *a, **k: None)
    yield
    store._ttl_cache.clear()


def _bars(day, period, upto=None):
    ts = data.bar_grid(pd.Timestamp(day), period)
    if upto is not None:
        ts = [t for t in ts if t <= pd.Timestamp(upto)]
    return pd.DataFrame([{"datetime": t, "open": 100.0, "close": 101.0,
                          "high": 102.0, "low": 99.0, "volume": 10.0} for t in ts])


class TestBarGrid:
    @pytest.mark.parametrize("period,count", [(1, 241), (5, 48), (15, 16), (30, 8), (60, 4)])
    def test_matches_exchange_grid(self, period, count):
        """与东财实际返回/本地沉淀的bar根数逐周期一致。"""
        assert data.bars_per_day(period) == count
        assert len(data.bar_grid(pd.Timestamp("2026-11-09"), period)) == count

    def test_five_minute_boundaries(self):
        g = [t.strftime("%H:%M") for t in data.bar_grid(pd.Timestamp("2026-11-09"), 5)]
        assert g[0] == "09:35" and g[23] == "11:30"
        assert g[24] == "13:05" and g[-1] == "15:00"

    def test_sixty_minute_boundaries(self):
        g = [t.strftime("%H:%M") for t in data.bar_grid(pd.Timestamp("2026-11-09"), 60)]
        assert g == ["10:30", "11:30", "14:00", "15:00"]

    @pytest.mark.parametrize("period", [5, 15, 30, 60])
    def test_no_bar_during_lunch_break(self, period):
        g = [t.strftime("%H:%M") for t in data.bar_grid(pd.Timestamp("2026-11-09"), period)]
        assert [x for x in g if "11:30" < x < "13:05"] == []


class TestCountMissingBars:
    def test_intraday_gap(self):
        now = pd.Timestamp("2026-11-09 10:00")
        assert data.count_missing_bars(pd.Timestamp("2026-11-09 09:40"), 5, now) == 5

    def test_forming_bar_is_counted(self):
        """09:32 时 09:35 这根仍在进行中，必须算待刷新，否则盘中永远刷不到最新bar。"""
        now = pd.Timestamp("2026-11-09 09:32")
        assert data.count_missing_bars(pd.Timestamp("2026-11-09 09:30"), 5, now) == 1

    def test_across_lunch_break(self):
        now = pd.Timestamp("2026-11-09 13:07")
        assert data.count_missing_bars(pd.Timestamp("2026-11-09 11:30"), 5, now) == 2

    def test_across_weekend(self):
        now = pd.Timestamp("2026-11-09 09:37")      # 周一
        assert data.count_missing_bars(pd.Timestamp("2026-11-06 15:00"), 5, now) == 2

    def test_complete_series_is_zero(self):
        t = pd.Timestamp("2026-11-09 15:00")
        assert data.count_missing_bars(t, 5, t) == 0

    def test_future_last_bar_is_zero(self):
        assert data.count_missing_bars(pd.Timestamp("2026-11-09 15:00"), 5,
                                       pd.Timestamp("2026-11-09 10:00")) == 0

    def test_cap_short_circuits_long_outage(self):
        n = data.count_missing_bars(pd.Timestamp("2026-01-05 09:35"), 5,
                                    pd.Timestamp("2026-11-09 15:00"), cap=10)
        assert n == 11


class TestExpectedLastBar:
    def test_partial_day_after_close_is_not_complete(self):
        """核心回归：收盘后当天只沉淀到09:40，不能按日期判定为完整。"""
        now = pd.Timestamp("2026-11-09 20:00")
        complete = data.expected_last_bar(5, now)
        assert complete == pd.Timestamp("2026-11-09 15:00")
        assert pd.Timestamp("2026-11-09 09:40") < complete

    def test_before_close_refers_to_previous_day(self):
        assert data.expected_last_bar(5, pd.Timestamp("2026-11-09 10:00")) == \
            pd.Timestamp("2026-11-06 15:00")


class TestInitialBegDate:
    @pytest.mark.parametrize("period", [5, 15, 30, 60])
    def test_window_covers_requested_bars(self, period):
        now = pd.Timestamp("2026-11-09 20:00")
        beg = pd.to_datetime(data.initial_beg_date(period, 100, now))
        days = sum(1 for i in range((now.normalize() - beg).days + 1)
                   if store.is_trading_day((beg + pd.Timedelta(days=i)).date()))
        assert days * data.bars_per_day(period) >= 100

    def test_larger_setting_walks_further_back(self):
        now = pd.Timestamp("2026-11-09 20:00")
        assert pd.to_datetime(data.initial_beg_date(5, 500, now)) < \
            pd.to_datetime(data.initial_beg_date(5, 100, now))


class TestAccumulateMinute:
    def test_first_fetch_uses_configured_initial_window(self, monkeypatch):
        monkeypatch.setattr(data, "_now", lambda: pd.Timestamp("2026-11-09 20:00"))
        seen = []

        def window(beg, end):
            seen.append((beg, end))
            return _bars("2026-11-09", 5)

        out = data.accumulate_minute("bond", "113001", "5", window)
        assert seen == [("20261105", "20261109")]      # 100根5分钟 -> 回溯3个交易日
        assert len(out) == 48

    def test_initial_bars_is_configurable(self, monkeypatch):
        monkeypatch.setattr(data, "_now", lambda: pd.Timestamp("2026-11-09 20:00"))
        monkeypatch.setattr(config, "FETCH_PARAMS", replace(config.FETCH_PARAMS, initial_bars=48))
        seen = []

        def window(beg, end):
            seen.append(beg)
            return _bars("2026-11-09", 5)

        data.accumulate_minute("bond", "113008", "5", window)
        assert seen == ["20261109"]                    # 只要1天 -> 不回溯

    def test_offhours_complete_skips_network(self, monkeypatch):
        monkeypatch.setattr(data, "_now", lambda: pd.Timestamp("2026-11-09 20:00"))
        store.merge_minute("bond", "113002", "5", _bars("2026-11-09", 5))

        def window(beg, end):
            raise AssertionError("盘外且已完整沉淀到15:00，不应走网络")

        assert len(data.accumulate_minute("bond", "113002", "5", window)) == 48

    def test_backfills_midseries_hole(self, monkeypatch):
        monkeypatch.setattr(data, "_now", lambda: pd.Timestamp("2026-11-09 20:00"))
        store.merge_minute("bond", "113003", "5", _bars("2026-11-09", 5, upto="2026-11-09 09:40"))
        seen = []

        def window(beg, end):
            seen.append((beg, end))
            return _bars("2026-11-09", 5)

        out = data.accumulate_minute("bond", "113003", "5", window)
        assert len(out) == 48
        assert out["datetime"].max() == pd.Timestamp("2026-11-09 15:00")
        assert seen == [("20261109", "20261109")]      # 09:40 回看2根=09:30，落在同日

    def test_huge_gap_falls_back_to_full_history(self, monkeypatch):
        monkeypatch.setattr(data, "_now", lambda: pd.Timestamp("2026-11-09 20:00"))
        monkeypatch.setattr(config, "FETCH_PARAMS", replace(config.FETCH_PARAMS, max_gap_bars=10))
        store.merge_minute("bond", "113004", "5", _bars("2026-11-06", 5))
        seen = []

        def window(beg, end):
            seen.append(beg)
            return _bars("2026-11-09", 5)

        data.accumulate_minute("bond", "113004", "5", window)
        assert seen == ["0"]

    def test_intraday_refreshes_forming_bar(self, monkeypatch):
        monkeypatch.setattr(data, "_now", lambda: pd.Timestamp("2026-11-09 09:32"))
        store.merge_minute("bond", "113007", "5", _bars("2026-11-09", 5, upto="2026-11-09 09:35"))
        seen = []

        def window(beg, end):
            seen.append(beg)
            df = _bars("2026-11-09", 5, upto="2026-11-09 09:35")
            df.loc[df.index[-1], "close"] = 105.0
            return df

        out = data.accumulate_minute("bond", "113007", "5", window)
        assert seen == ["20261109"]                    # 无缺口也要刷新进行中的最后一根
        assert out.iloc[-1]["close"] == 105.0

    def test_fetch_failure_falls_back_to_local(self, monkeypatch):
        monkeypatch.setattr(data, "_now", lambda: pd.Timestamp("2026-11-09 20:00"))
        store.merge_minute("bond", "113005", "5", _bars("2026-11-09", 5, upto="2026-11-09 09:40"))

        def window(beg, end):
            raise TimeoutError("数据源挂了")

        out = data.accumulate_minute("bond", "113005", "5", window)
        assert out["datetime"].max() == pd.Timestamp("2026-11-09 09:40")

    def test_no_local_and_failure_raises(self, monkeypatch):
        monkeypatch.setattr(data, "_now", lambda: pd.Timestamp("2026-11-09 20:00"))

        def window(beg, end):
            raise TimeoutError("数据源挂了")

        with pytest.raises(TimeoutError):
            data.accumulate_minute("bond", "113006", "5", window)
