"""增量技术指标与原 pandas 全量算法的数值一致性测试。"""
import numpy as np
import pandas as pd
from pandas.testing import assert_frame_equal, assert_series_equal

from stock_analysis.incremental_indicators import (
    clear_incremental_indicator_cache,
    get_incremental_indicators,
    incremental_indicator_info,
)
from stock_analysis.indicators import kdj, macd, rsi


def _frame(count=180):
    rng = np.random.default_rng(20261117)
    close = 100 + np.cumsum(rng.normal(0, 0.35, count))
    spread = rng.uniform(0.05, 0.8, count)
    return pd.DataFrame({
        "high": close + spread,
        "low": close - spread,
        "close": close,
    })


def _assert_matches_full(frame, key="bond:123456:5", period=14):
    actual_m, actual_k, actual_r = get_incremental_indicators(frame, key, period)
    expected_m = macd(frame["close"])
    expected_k = kdj(frame)
    expected_r = rsi(frame["close"], period)
    assert_frame_equal(actual_m, expected_m, check_exact=False, rtol=1e-11, atol=1e-11)
    assert_frame_equal(actual_k, expected_k, check_exact=False, rtol=1e-11, atol=1e-11)
    assert_series_equal(actual_r, expected_r, check_exact=False, rtol=1e-11, atol=1e-11)


def setup_function():
    clear_incremental_indicator_cache()


def test_initial_full_calculation_matches_reference():
    _assert_matches_full(_frame())


def test_revised_current_bar_recalculates_from_previous_confirmed_state():
    frame = _frame()
    get_incremental_indicators(frame, "bond:123456:5")
    frame.loc[frame.index[-1], ["high", "low", "close"]] = [
        frame["high"].iloc[-1] + 0.25,
        frame["low"].iloc[-1] - 0.12,
        frame["close"].iloc[-1] + 0.18,
    ]
    _assert_matches_full(frame)
    assert incremental_indicator_info()["replace"] == 1


def test_new_bar_is_appended_incrementally_and_matches_full():
    frame = _frame()
    get_incremental_indicators(frame, "bond:123456:5")
    next_close = float(frame["close"].iloc[-1] + 0.42)
    frame.loc[len(frame)] = {
        "high": next_close + 0.3,
        "low": next_close - 0.25,
        "close": next_close,
    }
    _assert_matches_full(frame)
    assert incremental_indicator_info()["append"] == 1


def test_historical_correction_forces_full_recalculation():
    frame = _frame()
    get_incremental_indicators(frame, "bond:123456:5")
    frame.loc[20, "close"] += 0.5
    _assert_matches_full(frame)
    assert incremental_indicator_info()["fallback"] == 1


def test_rsi_period_is_part_of_incremental_cache_key():
    frame = _frame()
    get_incremental_indicators(frame, "bond:123456:5", 14)
    _assert_matches_full(frame, period=7)
    assert incremental_indicator_info()["full"] == 2


def test_non_range_index_is_supported():
    frame = _frame().set_axis(range(100, 280))
    get_incremental_indicators(frame, "bond:123456:5")
    frame.loc[279, "close"] += 0.1
    _assert_matches_full(frame)
    assert incremental_indicator_info()["replace"] == 1
