# -*- coding: utf-8 -*-
"""超跌反弹组合回测的共享资金、风险预算与保护止损测试。"""
import numpy as np
import pandas as pd

from stock_analysis import portfolio
from stock_analysis.config import BOND_MINUTE_PARAMS


def _bars(offset=0.0):
    dates = pd.date_range("2026-01-05", periods=5, freq="B")
    opens = [100.0 + offset] * 5
    lows = [99.0 + offset, 97.5 + offset, 99.0 + offset, 99.0 + offset, 99.0 + offset]
    return pd.DataFrame({
        "datetime": dates + pd.Timedelta(hours=10),
        "date": dates,
        "open": opens,
        "high": [101.0 + offset] * 5,
        "low": lows,
        "close": [100.0 + offset] * 5,
        "volume": [1000.0] * 5,
    })


def _run(position_fraction, intrabar_stop=False):
    dfs = {"110001": _bars(), "110002": _bars(2.0)}
    overrides = {}
    for code, frame in dfs.items():
        entry = np.zeros(len(frame), dtype=bool)
        entry[0] = code == "110001"
        overrides[code] = {
            "entry": entry,
            "exit": np.zeros(len(frame), dtype=bool),
            "position_frac": np.full(len(frame), position_fraction),
        }
    params = type("Params", (), {"stop_loss": 0.02, "take_profit": 0.0})()
    return portfolio.run_portfolio(
        dfs, params, "off", 100000, None, None, 48 * 242,
        max_positions=2, max_position_pct=0.4, max_total_exposure=0.8,
        signal_overrides=overrides, intrabar_stop=intrabar_stop,
    )


def test_position_fraction_scales_shared_cash_allocation():
    full = _run(1.0)
    half = _run(0.5)
    full_trade = next(t for t in full["trades"] if t["code"] == "110001")
    half_trade = next(t for t in half["trades"] if t["code"] == "110001")
    assert half_trade["entry_cost"] < full_trade["entry_cost"]
    assert half_trade["entry_cost"] <= full_trade["entry_cost"] * 0.55


def test_intrabar_protective_stop_fills_at_stop_or_worse_gap_open():
    result = _run(1.0, intrabar_stop=True)
    trade = next(t for t in result["trades"] if t["code"] == "110001")
    assert trade["reason"] == "stop_loss"
    assert str(trade["exit_time"])[:10] == "2026-01-06"
    assert trade["exit_price"] <= 98.0
    assert trade["exit_fee"] > 0
    assert result["account"]["execution_model"]["intrabar_stop"] is True


def test_intrabar_stop_is_opt_in_for_existing_portfolio_strategies():
    result = _run(1.0, intrabar_stop=False)
    assert result["account"]["execution_model"]["intrabar_stop"] is False


def test_trailing_stop_uses_only_peak_confirmed_before_current_bar():
    frame = _bars()
    frame.loc[1, "open"] = 102.0
    frame.loc[1, "close"] = 102.0
    frame.loc[1, "high"] = 103.0
    frame.loc[1, "low"] = 101.5
    frame.loc[2:, "open"] = 102.8
    frame.loc[2:, "close"] = 102.8
    frame.loc[2:, "low"] = 102.5
    frame.loc[2:, "high"] = 103.0
    dfs = {"110001": frame, "110002": _bars(2.0)}
    overrides = {}
    for code, bars in dfs.items():
        entry = np.zeros(len(bars), dtype=bool)
        entry[0] = code == "110001"
        overrides[code] = {
            "entry": entry,
            "exit": np.zeros(len(bars), dtype=bool),
            "position_frac": np.ones(len(bars)),
        }
    params = type("Params", (), {"stop_loss": 0.02, "take_profit": 0.0})()
    result = portfolio.run_portfolio(
        dfs, params, "off", 100000, None, None, 48 * 242,
        max_positions=2, max_position_pct=0.4, max_total_exposure=0.8,
        signal_overrides=overrides, intrabar_stop=True,
        trail_activate=0.015, trail_dd=0.01,
    )
    trade = next(t for t in result["trades"] if t["code"] == "110001")
    assert trade["reason"] == "end_of_data"


def test_portfolio_rebound_failure_time_stop_exits_after_configured_bars():
    frame = _bars()
    frame.loc[1:, "low"] = 99.0
    frame.loc[1:, "close"] = 100.0
    dfs = {"110001": frame, "110002": _bars(2.0)}
    overrides = {}
    for code, bars in dfs.items():
        entry = np.zeros(len(bars), dtype=bool)
        entry[0] = code == "110001"
        overrides[code] = {
            "entry": entry,
            "exit": np.zeros(len(bars), dtype=bool),
            "position_frac": np.ones(len(bars)),
        }
    params = type("Params", (), {"stop_loss": 0.02, "take_profit": 0.0})()
    result = portfolio.run_portfolio(
        dfs, params, "off", 100000, None, None, 48 * 242,
        max_positions=2, max_position_pct=0.4, max_total_exposure=0.8,
        signal_overrides=overrides, intrabar_stop=True, failure_exit_bars=2,
    )
    trade = next(t for t in result["trades"] if t["code"] == "110001")
    assert trade["reason"] == "rebound_failure_time_stop"
    assert str(trade["exit_time"])[:10] == "2026-01-09"
