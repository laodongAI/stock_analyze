import pandas as pd

from stock_analysis import strategy_regression


def _bars(count=90):
    stamps = pd.date_range("2026-12-03 09:30", periods=count, freq="min")
    return pd.DataFrame({
        "datetime": stamps,
        "open": [100.0] * count,
        "high": [101.0] * count,
        "low": [99.0] * count,
        "close": [100.0] * count,
        "volume": [100.0] * count,
    })


def test_regression_executes_only_after_signal_cutoff(monkeypatch):
    def fake_decisions(*args, **kwargs):
        yield {
            "action": "BUY", "stage": "probe_20pct", "reason": "probe",
            "runtime": {"decision_at": "2026-12-03 09:40:00"},
        }
        yield {
            "action": "SELL", "stage": "exit_confirmed", "reason": "exit",
            "runtime": {"decision_at": "2026-12-03 09:45:00"},
        }

    monkeypatch.setattr(
        strategy_regression, "iter_historical_decisions", fake_decisions
    )
    result = strategy_regression.run_intraday_regression(
        _bars(), initial_cash=100_000, commission=0, min_commission=0,
        slippage=0, step_minutes=5,
    )
    assert result["metrics"]["closed_trades"] == 1
    assert result["trades"][0]["entry_time"] == "2026-12-03 09:40:00"
    assert result["trades"][0]["exit_time"] == "2026-12-03 09:45:00"
    assert result["execution_model"]["fill"] == "next_executable_1m_open"


def test_regression_rejects_missing_ohlcv():
    import pytest

    with pytest.raises(ValueError):
        strategy_regression.run_intraday_regression(
            pd.DataFrame({"datetime": pd.date_range("2026-12-03", periods=60, freq="min")})
        )


def test_regression_empty_signal_path_preserves_initial_equity(monkeypatch):
    def no_signals(*args, **kwargs):
        return iter(())

    monkeypatch.setattr(
        strategy_regression, "iter_historical_decisions", no_signals
    )
    result = strategy_regression.run_intraday_regression(_bars(), initial_cash=50_000)
    assert result["metrics"]["final_equity"] == 50_000
    assert result["metrics"]["total_return"] == 0
