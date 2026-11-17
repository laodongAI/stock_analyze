import json

import pandas as pd

from stock_analysis.backtest import compute_metrics


def test_drawdown_uses_initial_cash_as_first_high_water_mark():
    equity = pd.Series([95_000.0, 97_000.0, 96_000.0])
    metrics = compute_metrics(equity, pd.DataFrame(), 100_000.0, 252)
    assert metrics["max_drawdown"] == -0.05
    assert metrics["total_return"] == -0.04


def test_profit_factor_without_losses_is_json_safe():
    equity = pd.Series([100_000.0, 101_000.0, 102_000.0])
    trades = pd.DataFrame([{"pnl": 200.0, "ret": 0.002},
                           {"pnl": 300.0, "ret": 0.003}])
    metrics = compute_metrics(equity, trades, 100_000.0, 252)
    assert metrics["profit_factor"] is None
    assert metrics["expectancy"] == 250.0
    json.dumps(metrics, allow_nan=False)


def test_empty_equity_returns_safe_empty_metrics():
    metrics = compute_metrics(pd.Series(dtype=float), pd.DataFrame(), 100_000.0, 252)
    assert metrics["trades"] == 0
    assert metrics["profit_factor"] is None
    json.dumps(metrics, allow_nan=False)
