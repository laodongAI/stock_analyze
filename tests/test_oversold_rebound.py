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
    assert "entry" in result["bars"].columns
    assert result["bars"]["entry"].dtype == bool
    assert len(result["position_frac"]) == len(result["bars"])
    assert not result["entry"].any()
    assert result["summary"]["unknown_regime_bars"] == len(result["bars"])

from stock_analysis.backtest import run_backtest
from stock_analysis.config import CostParams, SignalParams


def test_intrabar_protective_stop_fills_at_stop_price_without_gap():
    bars = pd.DataFrame({
        "datetime": pd.date_range("2026-02-02 10:00", periods=3, freq="15min"),
        "date": pd.date_range("2026-02-02", periods=3, freq="15min").normalize(),
        "open": [100.0, 100.0, 99.0], "high": [100.5, 101.0, 99.5],
        "low": [99.5, 97.0, 98.5], "close": [100.0, 99.0, 99.0],
        "volume": [1000, 1000, 1000], "entry": [True, False, False],
    })
    cost = CostParams(commission=0, stamp_tax_sell=0, slippage=0,
                      min_commission=0, lot_size=10, t_plus_1=False)
    result = run_backtest(bars, "123456", SignalParams(stop_loss=0.02),
                          cost=cost, initial_cash=10000, intrabar_stop=True)
    assert len(result.trades) == 1
    assert result.trades.iloc[0]["reason"] == "protective_stop_intrabar"
    assert result.trades.iloc[0]["exit_price"] == pytest.approx(98.0)


def test_failure_time_stop_exits_after_no_rebound_window():
    bars = pd.DataFrame({
        "datetime": pd.date_range("2026-02-02 10:00", periods=6, freq="15min"),
        "date": pd.date_range("2026-02-02", periods=6, freq="15min").normalize(),
        "open": [100.0] * 6, "high": [100.1] * 6, "low": [99.9] * 6,
        "close": [100.0] * 6, "volume": [1000] * 6,
        "entry": [True, False, False, False, False, False],
    })
    cost = CostParams(commission=0, stamp_tax_sell=0, slippage=0,
                      min_commission=0, lot_size=10, t_plus_1=False)
    result = run_backtest(bars, "123456", SignalParams(stop_loss=0.02),
                          cost=cost, initial_cash=10000, failure_exit_bars=2)
    assert len(result.trades) == 1
    assert result.trades.iloc[0]["reason"] == "rebound_failure_time_stop"


from stock_analysis.oversold_rebound import (
    run_oversold_rebound_cost_stress, run_oversold_rebound_walk_forward,
)


def test_cost_stress_compares_one_one_point_five_and_two_x_costs():
    result = run_oversold_rebound_cost_stress(_bars(220), _index(), "123456")
    assert [x["cost_multiplier"] for x in result["scenarios"]] == [1.0, 1.5, 2.0]
    assert len({x["trades"] for x in result["scenarios"]}) == 1


def test_walk_forward_keeps_rules_frozen_and_returns_three_folds():
    result = run_oversold_rebound_walk_forward(
        _bars(360), _index(), "123456", n_splits=3, initial_history_ratio=0.5)
    assert result["validation"]["completed_folds"] == 3
    assert result["validation"]["method"] == "frozen_rule_rolling_out_of_sample"
    assert len(result["folds"]) == 3


from stock_analysis.oversold_rebound import run_oversold_rebound_backtest


def test_single_bond_backtest_exposes_daily_marked_to_market_returns():
    result = run_oversold_rebound_backtest(_bars(220), _index(), "123456", cash=100000)
    curve = result["daily_curve"]
    assert curve
    assert all({"date", "equity", "daily_pnl", "daily_return"} <= set(row) for row in curve)
    assert curve[0]["equity"] == pytest.approx(100000 + curve[0]["daily_pnl"])
    assert all(np.isfinite(row["daily_return"]) for row in curve)
