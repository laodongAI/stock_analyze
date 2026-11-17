# -*- coding: utf-8 -*-
"""图表指标内容指纹缓存测试。"""
import pandas as pd
import pytest

from stock_analysis.indicator_cache import (
    clear_indicator_cache,
    get_indicators,
    indicator_cache_info,
)


@pytest.fixture(autouse=True)
def _clear_cache():
    clear_indicator_cache()
    yield
    clear_indicator_cache()


def _bars(count: int = 40) -> pd.DataFrame:
    close = [100.0 + i * 0.15 + (i % 4) * 0.08 for i in range(count)]
    return pd.DataFrame({
        "high": [v + 0.6 for v in close],
        "low": [v - 0.5 for v in close],
        "close": close,
    })


def test_same_ohlc_content_reuses_indicators_across_dataframe_instances():
    first = _bars()
    second = first.copy(deep=True)

    a = get_indicators(first, rsi_period=14)
    b = get_indicators(second, rsi_period=14)

    assert all(left is right for left, right in zip(a, b, strict=True))
    assert indicator_cache_info() == {
        "size": 1, "max_entries": 128, "hits": 1, "misses": 1,
    }


def test_changed_current_bar_invalidates_indicator_cache():
    first = _bars()
    get_indicators(first)

    changed = first.copy(deep=True)
    changed.loc[changed.index[-1], "close"] += 0.25
    changed.loc[changed.index[-1], "high"] += 0.25
    get_indicators(changed)

    info = indicator_cache_info()
    assert info["misses"] == 2
    assert info["size"] == 2


def test_rsi_period_is_part_of_cache_key():
    bars = _bars()
    get_indicators(bars, rsi_period=14)
    get_indicators(bars, rsi_period=9)

    info = indicator_cache_info()
    assert info["misses"] == 2
    assert info["size"] == 2


def test_cache_is_bounded_by_lru_capacity():
    for i in range(140):
        bars = _bars()
        bars.loc[bars.index[-1], "close"] += i * 0.001
        get_indicators(bars)

    info = indicator_cache_info()
    assert info["size"] == info["max_entries"] == 128
    assert info["misses"] == 140
