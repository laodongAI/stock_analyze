# -*- coding: utf-8 -*-
"""自选股逐日策略回测 API 测试。"""
import pandas as pd
import pytest

from server.routers import favorites_backtest


def test_favorites_daily_backtest_respects_date_range_and_builds_equal_weight_curve(monkeypatch):
    monkeypatch.setattr(favorites_backtest, "fetch_index_daily",
                        lambda code: pd.DataFrame({"date": ["2026-01-01"], "close": [3000]}))
    monkeypatch.setattr(favorites_backtest, "fetch_bond_kline",
                        lambda code, period: pd.DataFrame({"datetime": pd.date_range("2026-01-01 09:45", periods=120, freq="15min")}))
    def fake_run(bars, index_daily, code, cash, params):
        return {
            "metrics": {"total_return": 0.02, "max_drawdown": -0.03, "trades": 2, "win_rate": 0.5},
            "daily_curve": [
                {"date": "2026-01-01", "equity": 100500, "daily_pnl": 500, "daily_return": 0.005},
                {"date": "2026-01-02", "equity": 101000, "daily_pnl": 500, "daily_return": 0.004975124},
            ],
            "trades": [], "signal_count": 3, "bars": 200,
            "risk": {}, "data_range": ["2026-01-01", "2026-01-02"],
        }
    monkeypatch.setattr(favorites_backtest.oversold_rebound, "run_oversold_rebound_backtest", fake_run)
    result = favorites_backtest.favorites_daily_backtest({
        "codes": ["123456"], "cash": 100000,
        "start_date": "2026-01-02", "end_date": "2026-01-02",
    })
    assert result["summary"]["loaded"] == 1
    assert len(result["daily_rows"]) == 1
    assert result["daily_rows"][0]["date"] == "2026-01-02"
    assert result["summary"]["portfolio_total_return"] == pytest.approx(0.004975124)
    assert result["results"][0]["metrics"]["period_total_return"] == pytest.approx(0.004975124)


def test_favorites_portfolio_uses_fixed_equal_initial_subaccounts_without_daily_rebalance(monkeypatch):
    monkeypatch.setattr(favorites_backtest, "fetch_index_daily",
                        lambda code: pd.DataFrame({"date": ["2026-01-01"], "close": [3000]}))
    monkeypatch.setattr(favorites_backtest, "fetch_bond_kline",
                        lambda code, period: pd.DataFrame({
                            "datetime": pd.date_range("2026-01-01 09:45", periods=120, freq="15min")
                        }))
    def fake_run(bars, index_daily, code, cash, params):
        curve = (
            [
                {"date": "2026-01-01", "equity": 100500, "daily_pnl": 500, "daily_return": 0.005},
                {"date": "2026-01-02", "equity": 101000, "daily_pnl": 500, "daily_return": 500 / 100500},
            ] if code == "111111" else [
                {"date": "2026-01-01", "equity": 99000, "daily_pnl": -1000, "daily_return": -0.01},
                {"date": "2026-01-02", "equity": 100000, "daily_pnl": 1000, "daily_return": 1000 / 99000},
            ]
        )
        return {
            "metrics": {"total_return": 0.0, "max_drawdown": 0.0, "trades": 0, "win_rate": 0.0},
            "daily_curve": curve, "trades": [], "signal_count": 0, "bars": 120,
            "risk": {}, "data_range": ["2026-01-01", "2026-01-02"],
        }
    monkeypatch.setattr(favorites_backtest.oversold_rebound, "run_oversold_rebound_backtest", fake_run)
    result = favorites_backtest.favorites_daily_backtest({
        "codes": ["111111", "222222"], "cash": 100000,
        "start_date": "2026-01-01", "end_date": "2026-01-02",
    })
    assert result["summary"]["portfolio_initial_equity"] == 200000
    assert result["daily_rows"][0]["daily_pnl"] == pytest.approx(-500)
    assert result["daily_rows"][0]["equity"] == pytest.approx(199500)
    assert result["daily_rows"][1]["daily_pnl"] == pytest.approx(1500)
    assert result["daily_rows"][1]["equity"] == pytest.approx(201000)
    assert result["summary"]["portfolio_final_equity"] == pytest.approx(201000)
    assert result["summary"]["portfolio_total_return"] == pytest.approx(0.005)
