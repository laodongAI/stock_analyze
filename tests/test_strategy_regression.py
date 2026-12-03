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
        "volume_source": ["eastmoney_push2his"] * count,
        "volume_unit": ["手"] * count,
        "volume_mode": ["per_bar"] * count,
        "volume_period": ["1"] * count,
    })


def test_regression_executes_only_after_signal_cutoff(monkeypatch):
    def fake_decisions(*args, **kwargs):
        yield {
            "action": "BUY", "stage": "probe_20pct", "reason": "probe",
            "runtime": {"decision_at": "2026-12-03 09:40:00", "signal_bar_at": "2026-12-03 09:39:00"},
        }
        yield {
            "action": "SELL", "stage": "exit_confirmed", "reason": "exit",
            "runtime": {"decision_at": "2026-12-03 09:45:00", "signal_bar_at": "2026-12-03 09:44:00"},
        }

    monkeypatch.setattr(
        strategy_regression, "iter_historical_decisions", fake_decisions
    )
    result = strategy_regression.run_intraday_regression(
        _bars(), daily_bars=pd.DataFrame({"date": ["2026-12-02"], "close": [100.0]}),
        listing_date="2020-01-01", bond_status="active",
        initial_cash=100_000, commission=0, min_commission=0,
        slippage=0, step_minutes=5,
    )
    assert result["metrics"]["closed_trades"] == 1
    assert result["trades"][0]["entry_time"] == "2026-12-03 09:40:00"
    assert result["trades"][0]["exit_time"] == "2026-12-03 09:47:00"
    assert result["metrics"]["fills"] == 6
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



def test_regression_position_size_respects_single_trade_two_percent_risk_budget(monkeypatch):
    def one_buy(*args, **kwargs):
        yield {
            "action": "BUY", "stage": "probe_20pct", "reason": "risk-budget",
            "runtime": {"decision_at": "2026-12-03 09:40:00",
                        "signal_bar_at": "2026-12-03 09:39:00"},
        }

    monkeypatch.setattr(strategy_regression, "iter_historical_decisions", one_buy)
    result = strategy_regression.run_intraday_regression(
        _bars(), daily_bars=pd.DataFrame({"date": ["2026-12-02"], "close": [100.0]}),
        listing_date="2020-01-01", bond_status="active",
        initial_cash=100_000, commission=0, min_commission=0,
        slippage=0, max_single_position_ratio=0.5, max_total_exposure=0.5,
        stop_loss_pct=0.02, max_trade_risk_ratio=0.002,
    )
    bought = sum(item["quantity"] for item in result["fill_records"] if item["side"] == "BUY")
    assert bought == 100
    assert result["execution_model"]["max_trade_risk_ratio"] == 0.002


def test_regression_rejects_invalid_live_risk_configuration():
    import pytest

    with pytest.raises(ValueError, match="单日亏损保护或单笔风险预算无效"):
        strategy_regression.run_intraday_regression(
            _bars(), max_trade_risk_ratio=0.03,
        )



def test_regression_daily_loss_limit_blocks_later_entries_same_day(monkeypatch):
    bars = _bars()
    bars.loc[bars.index >= 15, ["open", "high", "low", "close"]] = [98.0, 99.0, 97.5, 98.0]

    def decisions(*args, **kwargs):
        yield {
            "action": "BUY", "stage": "probe_20pct", "reason": "first-entry",
            "runtime": {"decision_at": "2026-12-03 09:40:00",
                        "signal_bar_at": "2026-12-03 09:39:00"},
        }
        yield {
            "action": "SELL", "stage": "exit_confirmed", "reason": "loss-exit",
            "runtime": {"decision_at": "2026-12-03 09:45:00",
                        "signal_bar_at": "2026-12-03 09:44:00"},
        }
        yield {
            "action": "BUY", "stage": "probe_20pct", "reason": "second-entry",
            "runtime": {"decision_at": "2026-12-03 09:50:00",
                        "signal_bar_at": "2026-12-03 09:49:00"},
        }

    monkeypatch.setattr(strategy_regression, "iter_historical_decisions", decisions)
    result = strategy_regression.run_intraday_regression(
        bars, daily_bars=pd.DataFrame({"date": ["2026-12-02"], "close": [100.0]}),
        listing_date="2020-01-01", bond_status="active",
        max_position_quantity=100, initial_cash=100_000,
        commission=0, min_commission=0, slippage=0,
        max_daily_loss_ratio=0.0001,
    )
    assert result["metrics"]["closed_trades"] == 1
    assert result["metrics"]["risk_rejections"] == 1
    assert "当日已实现亏损" in result["signal_records"][-1]["risk_rejection"]
    assert "触发日亏损保护" in result["signal_records"][-1]["risk_rejection"]
