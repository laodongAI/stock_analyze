# -*- coding: utf-8 -*-
"""多规律融合编译器测试：配置校验、维度融合和因果性。"""
import numpy as np
import pandas as pd
import pytest

from stock_analysis.strategy_fusion import build_fusion_signals


def _bars(days=5, bars_per_day=24):
    rows = []
    price = 100.0
    for day in pd.bdate_range("2026-01-05", periods=days):
        for i in range(bars_per_day):
            stamp = day + pd.Timedelta(hours=9, minutes=30 + i * 5)
            change = 0.001 + 0.001 * np.sin(i / 3)
            open_price = price
            price *= 1 + change
            rows.append({
                "datetime": stamp, "open": open_price,
                "high": max(open_price, price) * 1.002,
                "low": min(open_price, price) * 0.998,
                "close": price, "volume": 1000 + i * 10,
            })
    return pd.DataFrame(rows)


def test_fusion_requires_all_configured_dimensions_by_default():
    config = {
        "dimensions": {
            "trend": ["ma20_above", "ma20_rising"],
            "momentum": {"mode": "any", "conditions": ["macd_turn_up", "kdj_turn_up"]},
        },
    }
    result = build_fusion_signals(_bars(), config)
    expected = result["dimension_pass"]["trend"] & result["dimension_pass"]["momentum"]
    assert result["entry"].equals(expected)
    assert result["entry"].dtype == bool


def test_fusion_supports_weighted_score_and_optional_dimension():
    config = {
        "dimensions": {
            "trend": ["ma20_above"],
            "momentum": ["macd_bull"],
            "volume": ["volume_surge"],
        },
        "required_dimensions": ["trend", "momentum"],
        "weights": {"trend": 0.4, "momentum": 0.4, "volume": 0.2},
        "min_score": 0.8,
    }
    result = build_fusion_signals(_bars(), config)
    assert (result["score"] >= 0).all()
    assert (result["score"] <= 1).all()
    assert result["score_scope"] == "all_dimensions"
    assert sum(result["score_weights"].values()) == pytest.approx(1.0)
    assert not (result["entry"] & ~result["dimension_pass"]["trend"]).any()
    assert not (result["entry"] & ~result["dimension_pass"]["momentum"]).any()


def test_optional_dimension_score_is_not_diluted_by_required_dimensions():
    config = {
        "dimensions": {
            "trend": ["ma20_above"],
            "momentum": ["macd_bull"],
            "volume": ["volume_surge"],
        },
        "required_dimensions": ["trend", "momentum"],
        "weights": {"trend": 0.4, "momentum": 0.4, "volume": 0.2},
        "score_scope": "optional_dimensions",
        "min_score": 0.5,
    }
    result = build_fusion_signals(_bars(), config)
    optional_pass = result["dimension_pass"]["volume"]
    required_pass = result["dimension_pass"]["trend"] & result["dimension_pass"]["momentum"]
    assert result["score_scope"] == "optional_dimensions"
    assert result["score_dimensions"] == ["volume"]
    assert result["score_weights"] == {"volume": 1.0}
    assert result["entry"].equals(required_pass & optional_pass)
    assert (result["score"][~optional_pass] == 0).all()


def test_optional_score_scope_without_optional_dimensions_keeps_hard_gates():
    config = {
        "dimensions": {"trend": ["ma20_above"]},
        "required_dimensions": ["trend"],
        "score_scope": "optional_dimensions",
        "min_score": 0.95,
    }
    result = build_fusion_signals(_bars(), config)
    assert result["score_dimensions"] == []
    assert (result["score"] == 1.0).all()
    assert result["entry"].equals(result["dimension_pass"]["trend"])


def test_fusion_rejects_mutually_exclusive_conditions_in_one_dimension():
    from stock_analysis.strategy_fusion import validate_fusion_config

    with pytest.raises(ValueError, match="互斥条件"):
        validate_fusion_config({
            "dimensions": {"trend": ["ma20_rising", "ma20_falling"]},
        })


def test_optional_score_scope_rejects_zero_optional_weights():
    from stock_analysis.strategy_fusion import validate_fusion_config

    with pytest.raises(ValueError, match="可选维度权重"):
        validate_fusion_config({
            "dimensions": {
                "trend": ["ma20_above"],
                "volume": ["volume_surge"],
            },
            "required_dimensions": ["trend"],
            "weights": {"trend": 1, "volume": 0},
            "score_scope": "optional_dimensions",
        })


def test_stock_linkage_reports_missing_timestamp_coverage_separately():
    bars = _bars(days=5)
    stock = _bars(days=5)
    stock["datetime"] = stock["datetime"] + pd.Timedelta(minutes=1)
    config = {"dimensions": {"stock_linkage": ["stock_bond_aligned_up"]}}
    result = build_fusion_signals(bars, config, stock_bars=stock)
    assert result["stock_linkage_available"] is True
    assert result["stock_linkage_data_coverage"] == 0
    assert result["stock_linkage_missing_bars"] == len(bars)
    assert not result["entry"].any()


@pytest.mark.parametrize("scope", ["invalid", "", "all"])
def test_fusion_rejects_invalid_score_scope(scope):
    config = {
        "dimensions": {"trend": ["ma20_above"]},
        "score_scope": scope,
    }
    with pytest.raises(ValueError, match="score_scope"):
        build_fusion_signals(_bars(), config)


def test_fusion_exit_conditions_are_separate_from_entry_conditions():
    config = {
        "dimensions": {"trend": ["ma20_above"]},
        "exit": {"mode": "any", "conditions": ["macd_bear", "ma20_falling"]},
    }
    result = build_fusion_signals(_bars(), config)
    assert result["exit_sig"].equals(
        result["feature_masks"]["macd_bear"] | result["feature_masks"]["ma20_falling"]
    )


@pytest.mark.parametrize("config", [
    {},
    {"dimensions": {"trend": ["unknown_feature"]}},
    {"dimensions": {"trend": ["macd_bull"]}},
    {"dimensions": {"trend": ["ma20_above"]}, "min_score": 1.5},
    {"dimensions": {"trend": ["ma20_above"]}, "weights": {"trend": -1}},
])
def test_fusion_rejects_invalid_config(config):
    with pytest.raises(ValueError):
        build_fusion_signals(_bars(), config)


def test_fusion_signals_do_not_change_when_future_bars_change():
    bars = _bars(days=5)
    config = {
        "dimensions": {
            "trend": ["ma20_above", "ma20_rising"],
            "momentum": {"mode": "any", "conditions": ["macd_turn_up", "kdj_turn_up"]},
        }
    }
    original = build_fusion_signals(bars, config)["entry"]
    changed = bars.copy()
    changed.loc[80:, ["open", "high", "low", "close", "volume"]] *= 1.2
    revised = build_fusion_signals(changed, config)["entry"]
    assert original.iloc[:80].reset_index(drop=True).equals(
        revised.iloc[:80].reset_index(drop=True)
    )

def test_fusion_backtest_uses_shared_execution_engine_and_returns_ledger():
    from stock_analysis.strategy_fusion import run_fusion_backtest

    config = {
        "dimensions": {"trend": ["ma20_above"]},
        "required_dimensions": ["trend"],
        "min_score": 0.0,
    }
    result = run_fusion_backtest(
        _bars(days=6), "123456", config, cash=100000,
        max_hold_bars=6, intraday_only=True,
    )
    assert result["strategy"] == "pattern_fusion"
    assert result["execution"]["fill_rule"] == "signal_after_bar_close_next_executable_open"
    assert result["execution"]["cost_model"] == "BOND_COST"
    assert result["bars"] == 144
    assert "total_return" in result["metrics"]
    assert isinstance(result["trades"], list)
    assert result["equity"]["times"]

def test_stock_linkage_dimension_fails_closed_without_stock_data():
    config = {
        "dimensions": {"stock_linkage": ["stock_bond_aligned_up"]},
    }
    result = build_fusion_signals(_bars(), config)
    assert result["stock_linkage_available"] is False
    assert not result["entry"].any()


def test_stock_linkage_uses_only_timestamp_aligned_stock_bars():
    bars = _bars(days=5)
    stock = _bars(days=5)
    config = {
        "dimensions": {"stock_linkage": ["stock_bond_aligned_up"]},
    }
    result = build_fusion_signals(bars, config, stock_bars=stock)
    assert result["stock_linkage_available"] is True
    assert result["feature_masks"]["stock_bond_aligned_up"].any()

def test_stock_linkage_does_not_forward_fill_mismatched_timestamps():
    bars = _bars(days=5)
    stock = _bars(days=5)
    stock["datetime"] = stock["datetime"] + pd.Timedelta(minutes=1)
    config = {
        "dimensions": {"stock_linkage": ["stock_bond_aligned_up"]},
    }
    result = build_fusion_signals(bars, config, stock_bars=stock)
    assert result["stock_linkage_available"] is True
    assert not result["entry"].any()

def test_validate_fusion_config_without_market_data():
    from stock_analysis.strategy_fusion import validate_fusion_config

    config = {
        "dimensions": {
            "trend": ["ma20_above", "ma20_rising"],
            "momentum": {"mode": "any", "conditions": ["macd_turn_up", "kdj_turn_up"]},
        },
        "required_dimensions": ["trend", "momentum"],
        "weights": {"trend": 0.6, "momentum": 0.4},
        "min_score": 0.7,
        "exit": {"mode": "any", "conditions": ["macd_bear", "ma20_falling"]},
    }
    assert validate_fusion_config(config) is config


@pytest.mark.parametrize("config", [
    {"dimensions": {"trend": ["unknown"]}},
    {"dimensions": {"trend": ["ma20_above"]}, "required_dimensions": ["momentum"]},
    {"dimensions": {"trend": ["ma20_above"]}, "weights": {"other": 1}},
    {"dimensions": {"trend": ["ma20_above"]}, "weights": {"trend": 0}},
    {"dimensions": {"trend": ["ma20_above"]}, "min_score": float("nan")},
])
def test_validate_fusion_config_rejects_invalid_saved_definitions(config):
    from stock_analysis.strategy_fusion import validate_fusion_config

    with pytest.raises(ValueError):
        validate_fusion_config(config)

def test_vwap_features_reset_at_each_trading_day_and_are_selectable():
    bars = _bars(days=5)
    # 将每根 bar 的 high/low/open 与 close 对齐，使每个交易日第一根 bar 的 VWAP=close。
    bars["open"] = bars["close"]
    bars["high"] = bars["close"]
    bars["low"] = bars["close"]
    config = {"dimensions": {"vwap": ["vwap_above", "vwap_slope_up"]}}
    result = build_fusion_signals(bars, config)
    second_day_first_bar = 24
    assert result["feature_masks"]["vwap_above"].dtype == bool
    assert not bool(result["feature_masks"]["vwap_above"].iloc[second_day_first_bar])
    assert "vwap" in result["dimension_pass"]
    assert result["entry"].equals(result["dimension_pass"]["vwap"])


def test_vwap_features_are_causal_when_future_bars_change():
    bars = _bars(days=5)
    config = {
        "dimensions": {
            "trend": ["ma20_above", "ma20_rising"],
            "vwap": ["vwap_above", "vwap_reclaim", "vwap_pullback", "vwap_slope_up"],
        }
    }
    original = build_fusion_signals(bars, config)["entry"]
    changed = bars.copy()
    changed.loc[80:, ["open", "high", "low", "close", "volume"]] *= 1.2
    revised = build_fusion_signals(changed, config)["entry"]
    assert original.iloc[:80].reset_index(drop=True).equals(
        revised.iloc[:80].reset_index(drop=True)
    )

