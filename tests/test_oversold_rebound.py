# -*- coding: utf-8 -*-
"""可转债超跌止跌反弹策略测试。"""
import numpy as np
import pandas as pd
import pytest
from stock_analysis.oversold_rebound import DEFAULTS, _market_regime_by_prior_day, build_oversold_rebound_signals

def _bars(n=180):
    stamps = pd.date_range("2026-01-05 09:30", periods=n, freq="15min")
    close = 110 - np.linspace(0, 8, n) + np.sin(np.arange(n) / 3) * 0.2
    return pd.DataFrame({"datetime": stamps, "open": close + 0.05,
        "high": close + 0.12, "low": close - 0.15, "close": close,
        "volume": np.full(n, 1000.0)})

def _index():
    dates = pd.bdate_range("2025-11-01", periods=45)
    return pd.DataFrame({"date": dates, "close": np.linspace(3000, 3100, len(dates))})

def test_market_regime_uses_only_prior_completed_daily_bar():
    bars = _bars(60)
    idx = _index()
    first = _market_regime_by_prior_day(bars, idx)
    idx2 = pd.concat([idx, pd.DataFrame({"date": [pd.Timestamp("2026-01-05")], "close": [1e6]})])
    assert _market_regime_by_prior_day(bars, idx2).equals(first)
    assert first.iloc[0] == "normal"

def test_missing_index_fails_closed():
    with pytest.raises(ValueError, match="缺少指数日线"):
        build_oversold_rebound_signals(_bars(), pd.DataFrame())

def test_stop_loss_cannot_exceed_two_percent():
    with pytest.raises(ValueError, match="固定为2%"):
        build_oversold_rebound_signals(_bars(), _index(), {**DEFAULTS, "stop_loss": 0.025})

def test_unknown_regime_disables_entries_and_sizes():
    idx = pd.DataFrame({"date": pd.bdate_range("2025-12-01", periods=10), "close": np.linspace(3000, 3100, 10)})
    result = build_oversold_rebound_signals(_bars(), idx)
    assert len(result["entry"]) == len(result["bars"])
    assert len(result["position_frac"]) == len(result["bars"])
    assert not result["entry"].any()
    assert result["summary"]["unknown_regime_bars"] == len(result["bars"])
