# -*- coding: utf-8 -*-
"""CT5：5分钟累计K线重采样的午休缺口与桶边界（resample_minute_from5 / resample_weekly）。"""
import pandas as pd

from stock_analysis.data import resample_minute_from5, resample_weekly


def _bar(dt_str, open_, close, high=None, low=None, vol=100):
    return {"datetime": pd.Timestamp(dt_str), "open": open_, "close": close,
            "high": high if high is not None else max(open_, close),
            "low": low if low is not None else min(open_, close), "volume": vol}


class TestResampleFrom5:
    def test_lunch_break_boundary(self):
        """11:30 是上午最后一桶；13:05/13:10 归入 13:15，绝不与上午混合。"""
        df = pd.DataFrame([
            _bar("2026-11-09 11:25:00", 100, 101),
            _bar("2026-11-09 11:30:00", 101, 102),
            _bar("2026-11-09 13:05:00", 103, 104),
            _bar("2026-11-09 13:10:00", 104, 105),
        ])
        out = resample_minute_from5(df, 15)
        buckets = list(out["datetime"])
        assert pd.Timestamp("2026-11-09 11:30:00") in buckets
        assert pd.Timestamp("2026-11-09 13:15:00") in buckets
        # 午休期间（11:30~13:15）不得产生桶
        noon = [b for b in buckets if pd.Timestamp("2026-11-09 11:30:00") < b
                < pd.Timestamp("2026-11-09 13:15:00")]
        assert noon == []

    def test_ohlc_aggregation(self):
        df = pd.DataFrame([
            _bar("2026-11-09 13:05:00", 103, 104, high=106, low=102, vol=10),
            _bar("2026-11-09 13:10:00", 104, 105, high=107, low=103, vol=20),
        ])
        out = resample_minute_from5(df, 15)
        assert len(out) == 1
        row = out.iloc[0]
        assert row["open"] == 103 and row["close"] == 105
        assert row["high"] == 107 and row["low"] == 102
        assert row["volume"] == 30

    def test_bucket_ceiling_rule(self):
        """桶 = (bar结束时间-1s) 向上取整：13:15 整点的 bar 归 13:15 桶。"""
        df = pd.DataFrame([_bar("2026-11-09 13:15:00", 100, 101)])
        out = resample_minute_from5(df, 15)
        assert out.iloc[0]["datetime"] == pd.Timestamp("2026-11-09 13:15:00")

    def test_empty_passthrough(self):
        empty = pd.DataFrame(columns=["datetime", "open", "high", "low", "close", "volume"])
        assert resample_minute_from5(empty, 15).empty


class TestResampleWeekly:
    def test_same_week_aggregated(self):
        df = pd.DataFrame([
            {"date": pd.Timestamp("2026-11-02"), "open": 100, "close": 101,
             "high": 102, "low": 99, "volume": 10},
            {"date": pd.Timestamp("2026-11-06"), "open": 101, "close": 103,
             "high": 104, "low": 100, "volume": 20},
        ])
        out = resample_weekly(df)
        assert len(out) == 1
        row = out.iloc[0]
        assert row["date"] == pd.Timestamp("2026-11-06")   # 标签取周内最后交易日
        assert row["open"] == 100 and row["close"] == 103 and row["volume"] == 30

    def test_week_boundary_split(self):
        """周一与上周五不同桶。"""
        df = pd.DataFrame([
            {"date": pd.Timestamp("2026-11-06"), "open": 100, "close": 100,
             "high": 100, "low": 100, "volume": 10},   # 周五
            {"date": pd.Timestamp("2026-11-09"), "open": 100, "close": 100,
             "high": 100, "low": 100, "volume": 10},   # 周一
        ])
        assert len(resample_weekly(df)) == 2
