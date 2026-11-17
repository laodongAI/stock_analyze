# -*- coding: utf-8 -*-
"""融合策略共享资金组合执行测试。"""
import numpy as np
import pandas as pd

from stock_analysis import portfolio
from stock_analysis.config import BOND_MINUTE_PARAMS


def _bars(days=6, bars_per_day=24, offset=0.0):
    rows = []
    price = 100.0 + offset
    for day in pd.bdate_range("2026-01-05", periods=days):
        for i in range(bars_per_day):
            stamp = day + pd.Timedelta(hours=9, minutes=30 + i * 5)
            open_price = price
            price *= 1.0005
            rows.append({
                "datetime": stamp, "date": day, "open": open_price,
                "high": price * 1.002, "low": open_price * 0.998,
                "close": price, "volume": 1000 + i * 5,
            })
    return pd.DataFrame(rows)


def test_portfolio_engine_accepts_fusion_signal_overrides_and_shared_cash():
    dfs = {code: _bars(offset=i) for i, code in enumerate(("110001", "110002", "110003"))}
    overrides = {}
    for code, df in dfs.items():
        entry = np.zeros(len(df), dtype=bool)
        exit_signal = np.zeros(len(df), dtype=bool)
        entry[30] = True
        exit_signal[50] = True
        overrides[code] = {"entry": entry, "exit": exit_signal}

    result = portfolio.run_portfolio(
        dfs, BOND_MINUTE_PARAMS, "off", 100000, None, None, 48 * 242,
        max_positions=2, max_position_pct=0.25, max_total_exposure=0.8,
        signal_overrides=overrides, max_hold_bars=80,
    )
    assert result["account"]["model"] == "shared_cash"
    assert result["account"]["initial_cash"] == 100000
    assert result["metrics"]["trades"] >= 1
    assert all(trade["reason"] == "fusion_exit" for trade in result["trades"])
    assert result["account"]["max_positions"] == 2

def test_fixed_config_walk_forward_splits_out_of_sample_windows():
    from stock_analysis.strategy_fusion import run_fusion_portfolio_walk_forward

    dfs = {code: _bars(offset=i) for i, code in enumerate(("110001", "110002"))}
    result = run_fusion_portfolio_walk_forward(
        dfs, {"110001": None, "110002": None}, list(dfs),
        {"dimensions": {"trend": ["ma20_above"]},
         "required_dimensions": ["trend"], "min_score": 0.0},
        cash=100000, max_hold_bars=80, intraday_only=False,
        n_splits=2, initial_history_ratio=0.4,
    )
    assert result["validation"]["method"] == "fixed_config_rolling_out_of_sample"
    assert result["validation"]["total_folds"] == 2
    assert len(result["folds"]) == 2
    assert "不拼接复利" in result["validation"]["return_basis"]

def test_intraday_exit_does_not_roll_into_next_day_when_later_bars_are_missing():
    from stock_analysis import portfolio

    day1 = pd.Timestamp("2026-01-05")
    day2 = pd.Timestamp("2026-01-06")
    times = [day1 + pd.Timedelta(hours=14, minutes=40),
             day1 + pd.Timedelta(hours=14, minutes=45),
             day2 + pd.Timedelta(hours=9, minutes=35)]
    source = pd.DataFrame({
        "datetime": times, "date": [day1, day1, day2],
        "open": [100.0, 100.2, 101.0], "high": [100.3, 100.5, 101.2],
        "low": [99.8, 100.0, 100.8], "close": [100.2, 100.4, 101.1],
        "volume": [1000.0, 1000.0, 1000.0],
    })
    dfs = {"110001": source, "110002": source.copy()}
    overrides = {
        code: {"entry": [True, False, False], "exit": [False, False, False]}
        for code in dfs
    }
    result = portfolio.run_portfolio(
        dfs, BOND_MINUTE_PARAMS, "off", 100000, None, None, 48 * 242,
        max_positions=2, max_position_pct=0.25, max_total_exposure=0.8,
        signal_overrides=overrides, max_hold_bars=80, intraday_only=True,
    )
    assert len(result["trades"]) == 2
    assert all(trade["reason"] == "intraday_close_data_gap" for trade in result["trades"])
    assert all(str(trade["exit_time"]).startswith("2026-01-05") for trade in result["trades"])

def test_portfolio_cost_stress_changes_returns_without_changing_signal_count():
    from dataclasses import replace
    from stock_analysis.config import BOND_COST

    dfs = {code: _bars(offset=i) for i, code in enumerate(("110001", "110002"))}
    overrides = {}
    for code, df in dfs.items():
        entry = np.zeros(len(df), dtype=bool)
        exit_signal = np.zeros(len(df), dtype=bool)
        entry[30] = True
        exit_signal[50] = True
        overrides[code] = {"entry": entry, "exit": exit_signal}
    base = portfolio.run_portfolio(
        dfs, BOND_MINUTE_PARAMS, "off", 100000, None, None, 48 * 242,
        signal_overrides=overrides, max_hold_bars=80,
    )
    stressed_cost = replace(
        BOND_COST, commission=BOND_COST.commission * 2,
        slippage=BOND_COST.slippage * 2,
    )
    stressed = portfolio.run_portfolio(
        dfs, BOND_MINUTE_PARAMS, "off", 100000, None, None, 48 * 242,
        signal_overrides=overrides, max_hold_bars=80, cost=stressed_cost,
    )
    assert base["metrics"]["trades"] == stressed["metrics"]["trades"]
    assert stressed["metrics"]["total_return"] <= base["metrics"]["total_return"]

