# -*- coding: utf-8 -*-
"""融合策略消融实验与大盘状态识别测试。"""
import numpy as np
import pandas as pd

from stock_analysis import strategy_fusion


def _bond_bars(days=6, bars_per_day=24, offset=0.0):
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


def _index_bars(days=100):
    dates = pd.bdate_range("2025-08-01", periods=days)
    close = np.linspace(3000, 3300, days)
    return pd.DataFrame({"date": dates, "close": close})


def _config():
    return {
        "dimensions": {
            "trend": ["ma20_above", "ma20_rising"],
            "momentum": {"mode": "any", "conditions": ["macd_turn_up", "kdj_turn_up"]},
            "volume": ["volume_surge"],
            "stock_linkage": ["stock_bond_aligned_up"],
        },
        "required_dimensions": ["trend", "momentum"],
        "weights": {"trend": 0.35, "momentum": 0.35, "volume": 0.2, "stock_linkage": 0.1},
        "min_score": 0.5,
        "exit": {"mode": "any", "conditions": ["macd_bear", "ma20_falling"]},
    }


def test_ablation_variants_keep_baseline_and_requested_leave_one_out():
    variants = strategy_fusion.build_fusion_ablation_variants(_config())
    keys = {item["key"] for item in variants}
    assert "baseline" in keys
    assert "without_volume" in keys
    assert "without_stock_linkage" in keys
    assert "without_momentum" in keys
    assert "without_trend" in keys
    assert all(item["config"]["required_dimensions"] for item in variants)


def test_ablation_runs_all_variants_with_same_codes_and_reports_baseline_delta():
    dfs = {"110001": _bond_bars(), "110002": _bond_bars(offset=1)}
    result = strategy_fusion.run_fusion_ablation(
        dfs, {"110001": None, "110002": None}, list(dfs), _config(),
        cash=100000, max_hold_bars=80, intraday_only=False, max_variants=8,
    )
    assert result["method"] == "controlled_dimension_ablation"
    assert result["codes"] == list(dfs)
    assert result["variants"][0]["key"] == "baseline"
    assert result["variants"][0]["return_delta_vs_baseline"] == 0
    assert all("metrics" in item for item in result["variants"])


def test_market_regime_classifier_identifies_uptrend_without_lookahead():
    regimes = strategy_fusion.classify_market_regimes(_index_bars())
    assert regimes.iloc[-1]["regime"] == "bull"
    assert regimes.iloc[-1]["ma20"] > 0


def test_market_regime_alignment_uses_previous_completed_index_day_only():
    regime_daily = pd.DataFrame({
        "date": pd.to_datetime(["2026-01-05", "2026-01-06"]),
        "regime": ["bull", "bear"],
    })
    bars = pd.DataFrame({
        "datetime": pd.to_datetime([
            "2026-01-05 09:35", "2026-01-06 09:35", "2026-01-07 09:35",
        ])
    })
    states = strategy_fusion.align_market_regimes_to_bars(bars, regime_daily)
    assert states.tolist() == ["unknown", "bull", "bear"]


def test_market_regime_analysis_returns_four_state_scenarios():
    dfs = {"110001": _bond_bars(), "110002": _bond_bars(offset=1)}
    result = strategy_fusion.run_fusion_market_regime_analysis(
        dfs, {"110001": None, "110002": None}, list(dfs), _config(),
        _index_bars(), cash=100000, max_hold_bars=80, intraday_only=False,
    )
    assert result["method"] == "previous_completed_index_day_regime_filter"
    assert [item["regime"] for item in result["scenarios"]] == [
        "bull", "sideways", "bear", "high_risk",
    ]
    assert "前一已完成交易日" in result["regime_thresholds"]["mapping"]


def test_market_regime_marks_indicator_warmup_as_unknown_and_shock_as_high_risk():
    bars = _index_bars(100)
    regimes = strategy_fusion.classify_market_regimes(bars)
    assert regimes.iloc[0]["regime"] == "unknown"
    shocked = bars.copy()
    shocked.loc[99, "close"] = shocked.loc[98, "close"] * 0.96
    stressed = strategy_fusion.classify_market_regimes(shocked)
    assert stressed.iloc[-1]["regime"] == "high_risk"


def test_ablation_reports_cross_bond_stability_fields():
    dfs = {"110001": _bond_bars(), "110002": _bond_bars(offset=1)}
    result = strategy_fusion.run_fusion_ablation(
        dfs, {"110001": None, "110002": None}, list(dfs), _config(),
        cash=100000, max_hold_bars=80, intraday_only=False, max_variants=4,
    )
    baseline = result["variants"][0]
    assert "positive_bond_ratio" in baseline
    assert "worst_bond_return" in baseline
    assert len(baseline["per_bond"]) == 2


def test_regime_dimension_matrix_runs_fixed_oos_cells_with_cost_and_risk_profiles(monkeypatch):
    calls = []

    def fake_portfolio(dfs, params, market_mode, cash, sh_index, cyb_index,
                       bars_per_year, **kwargs):
        calls.append({
            "codes": list(dfs), "cost": kwargs.get("cost"),
            "entries": sum(sum(x["entry"]) for x in kwargs["signal_overrides"].values()),
            "max_position_pct": kwargs["max_position_pct"],
            "max_total_exposure": kwargs["max_total_exposure"],
            "max_hold_bars": kwargs["max_hold_bars"],
        })
        return {
            "metrics": {"total_return": 0.01, "max_drawdown": -0.02,
                        "sharpe": 1.0, "win_rate": 0.6, "trades": 2},
            "trades": [{}, {}],
            "account": {"rejected_entries": 0, "max_exposure_seen": 0.3},
        }

    monkeypatch.setattr(strategy_fusion, "run_portfolio", fake_portfolio)
    dfs = {"110001": _bond_bars(days=12), "110002": _bond_bars(days=12, offset=1)}
    result = strategy_fusion.run_fusion_regime_combination_matrix(
        dfs, {"110001": None, "110002": None}, list(dfs), _config(),
        _index_bars(120), cash=100000, max_variants=2, n_splits=2,
        initial_history_ratio=0.5,
    )
    assert result["method"] == "regime_dimension_risk_cost_rolling_oos_matrix"
    assert result["validation"]["config_frozen"] is True
    assert result["validation"]["completed_folds"] == 2
    assert result["cell_count"] == len(calls)
    assert set(result["regimes"]) == {"bull", "sideways", "bear", "high_risk"}
    assert result["cost_multipliers"] == [1.0, 1.5, 2.0]
    assert {x["risk_profile"] for x in result["cells"]} == {"保守", "均衡", "积极"}
    assert len(result["cells"]) == len(calls)
    assert len(result["summaries"]) == 4 * 2 * 3 * 3
    assert all(len(x["codes"]) == 2 for x in result["cells"])
    assert all(x["completed_folds"] == 2 for x in result["summaries"])
