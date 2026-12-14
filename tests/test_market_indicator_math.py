from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]

from domains.market.indicator_math import (
    atr_values,
    ema_values,
    kdj_values,
    macd_values,
    rsi_values,
)


def _series(values):
    return pd.Series(
        [np.nan if value is None else value for value in values],
        dtype="float64",
    )


@pytest.mark.parametrize(
    "values,span,min_periods",
    [
        ([1.0, 2.0, 3.0, 4.0], 3, 0),
        ([None, 1.0, 2.0, None, 3.0, 4.0], 3, 2),
        ([1.0, None, 2.0, 3.0, None, 4.0, 5.0], 5, 3),
    ],
)
def test_shared_ema_matches_pandas_adjust_false_and_warmup(values, span, min_periods):
    actual = ema_values(values, span, min_periods=min_periods)
    expected = _series(values).ewm(
        span=span, adjust=False, min_periods=min_periods
    ).mean().tolist()
    actual_values = [np.nan if value is None else value for value in actual]
    assert np.allclose(actual_values, expected, equal_nan=True, atol=1e-12)


def test_shared_macd_matches_pandas_for_default_and_v1_staged_warmup():
    values = [100.0 + index * 0.2 + np.sin(index / 4) for index in range(80)]
    close = _series(values)
    for warmup in (0, 12):
        dif, dea, hist = macd_values(
            values,
            fast_min_periods=warmup,
            slow_min_periods=26 if warmup else 0,
            signal_min_periods=9 if warmup else 0,
        )
        fast = close.ewm(
            span=12, adjust=False, min_periods=warmup
        ).mean()
        slow = close.ewm(
            span=26, adjust=False, min_periods=26 if warmup else 0
        ).mean()
        expected_dif = fast - slow
        expected_dea = expected_dif.ewm(
            span=9, adjust=False, min_periods=9 if warmup else 0
        ).mean()
        expected_hist = 2 * (expected_dif - expected_dea)
        for actual, expected in zip(
            (dif, dea, hist),
            (expected_dif, expected_dea, expected_hist),
            strict=True,
        ):
            values_actual = [np.nan if value is None else value for value in actual]
            assert np.allclose(
                values_actual, expected.to_numpy(), equal_nan=True, atol=1e-12
            )


def test_shared_kdj_rsi_and_atr_match_pandas_formulas():
    index = pd.RangeIndex(100)
    close = pd.Series(100 + np.cumsum(np.sin(np.arange(100) / 5)), index=index)
    high = close + 1.5 + (np.arange(100) % 4) * 0.1
    low = close - 1.2 - (np.arange(100) % 3) * 0.1
    high.iloc[10] = np.nan
    low.iloc[20] = np.nan
    close.iloc[30] = np.nan

    k, d, j = kdj_values(high.tolist(), low.tolist(), close.tolist(), 9)
    low_n = low.rolling(9, min_periods=1).min()
    high_n = high.rolling(9, min_periods=1).max()
    rsv = ((close - low_n) / (high_n - low_n).replace(0, np.nan) * 100).fillna(50)
    expected_k = rsv.ewm(alpha=1 / 3, adjust=False).mean()
    expected_d = expected_k.ewm(alpha=1 / 3, adjust=False).mean()
    expected_j = 3 * expected_k - 2 * expected_d
    for actual, expected in zip((k, d, j), (expected_k, expected_d, expected_j), strict=True):
        assert np.allclose(actual, expected.to_numpy(), atol=1e-12)

    rsi = rsi_values(close.tolist(), 14)
    delta = close.diff()
    up = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    down = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    expected_rsi = (100 - 100 / (1 + up / down.replace(0, np.nan))).fillna(50)
    assert np.allclose(rsi, expected_rsi.to_numpy(), atol=1e-12)

    atr = atr_values(high.tolist(), low.tolist(), close.tolist(), 14)
    previous = close.shift(1)
    true_range = pd.concat(
        [high - low, (high - previous).abs(), (low - previous).abs()],
        axis=1,
    ).max(axis=1)
    expected_atr = true_range.rolling(14, min_periods=1).mean()
    assert np.allclose(atr, expected_atr.to_numpy(), atol=1e-12)


def test_strategy_v2_indicator_service_has_no_parallel_macd_kdj_rsi_atr_formula():
    source = (
        PROJECT_ROOT / "backend" / "strategy_v2" / "indicators" / "service.py"
    ).read_text(encoding="utf-8")
    assert "domains.market.indicator_math" in source
    assert "ewm(" not in source
    assert "def _ema(" not in source
    assert "def _rsi(" not in source
