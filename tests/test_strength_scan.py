# -*- coding: utf-8 -*-
"""开盘强势扫描：因果边界、缺失数据和评分测试。"""
import pandas as pd

from stock_analysis.strength_scan import score_bond_features


def _bars(days=4):
    frames = []
    dates = pd.bdate_range("2026-11-23", periods=days)
    for day_i, day in enumerate(dates):
        stamp = pd.Timestamp(day).replace(hour=9, minute=45)
        base = 100 + day_i * 0.5
        frames.append({
            "datetime": stamp, "open": base, "high": base + 0.8,
            "low": base - 0.2, "close": base + 0.5,
            "volume": 1000 + day_i * 100,
        })
        for slot in range(1, 15):
            ts = stamp + pd.Timedelta(minutes=15 * slot)
            px = base + 0.5 + slot * 0.02
            frames.append({
                "datetime": ts, "open": px - 0.02, "high": px + 0.1,
                "low": px - 0.1, "close": px, "volume": 800 + slot,
            })
    return pd.DataFrame(frames)


def test_opening_score_uses_only_first_completed_bar_of_target_day():
    bars = _bars()
    target = bars["datetime"].dt.date.max()
    baseline = score_bond_features(bars, as_of=target)
    # 修改目标日 10:00 之后的极端行情，不应改变开盘评分和信号时间。
    changed = bars.copy()
    later = changed["datetime"].dt.date == target
    later &= changed["datetime"].dt.time > pd.Timestamp("09:45").time()
    changed.loc[later, ["open", "high", "low", "close", "volume"]] = [1, 999, 0.1, 900, 999999]
    altered = score_bond_features(changed, as_of=target)
    assert altered["opening_return_pct"] == baseline["opening_return_pct"]
    assert altered["opening_volume_ratio"] == baseline["opening_volume_ratio"]
    assert altered["signal_time"] == baseline["signal_time"]


def test_opening_scan_requires_0945_bar():
    bars = _bars()
    target = bars["datetime"].dt.date.max()
    bars = bars[bars["datetime"].dt.date < target]
    result = score_bond_features(bars, as_of=target)
    assert result["eligible"] is False
    assert "09:45" in result["reason"]


def test_missing_factors_are_penalized_not_filled_with_neutral_values():
    bars = _bars()
    target = bars["datetime"].dt.date.max()
    with_stock = score_bond_features(bars, stock_bars=bars, as_of=target)
    without_stock = score_bond_features(bars, stock_bars=None, as_of=target)
    assert with_stock["data_coverage"] > without_stock["data_coverage"]
    assert with_stock["score"] >= without_stock["score"]
