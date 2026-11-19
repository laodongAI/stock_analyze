import pandas as pd
import pytest

from stock_analysis import portfolio


def _bars(code: str) -> pd.DataFrame:
    dates = pd.date_range("2026-01-05", periods=5, freq="B")
    return pd.DataFrame({
        "date": dates,
        "open": [100.0] * 5,
        "high": [101.0, 102.0, 103.0, 102.0, 104.0],
        "low": [99.0] * 5,
        "close": [100.0, 101.0, 102.0, 101.0, 103.0],
        "volume": [1000.0] * 5,
        "code": [code] * 5,
    })


def _fake_signals(df, *args, **kwargs):
    out = df.copy()
    out["entry"] = False
    out.loc[0, "entry"] = True
    out["trend_break"] = False
    out["stag_bear"] = False
    return out


def _run(monkeypatch, max_positions):
    monkeypatch.setattr(portfolio, "build_signals", _fake_signals)
    dfs = {"110001": _bars("110001"), "110002": _bars("110002")}
    return portfolio.run_portfolio(
        dfs=dfs, p=type("Params", (), {"stop_loss": 0.5, "take_profit": 0.0})(),
        market_mode="off", cash=10_000, sh_index=None, cyb_index=None,
        bars_per_year=252, max_positions=max_positions,
        max_position_pct=0.5, max_total_exposure=0.95,
    )


def test_portfolio_uses_one_shared_cash_account(monkeypatch):
    result = _run(monkeypatch, max_positions=1)

    assert result["metrics"]["account_model"] == "shared_cash"
    assert result["account"]["initial_cash"] == 10_000
    assert result["account"]["open_positions"] == 0
    assert len(result["trades"]) == 1
    assert result["trades"][0]["code"] == "110001"
    assert result["account"]["rejected_entries"] == 1
    assert 0 < result["metrics"]["final_equity"] < 11_000


def test_portfolio_allocations_respect_position_and_exposure_caps(monkeypatch):
    result = _run(monkeypatch, max_positions=2)

    assert len(result["trades"]) == 2
    assert result["account"]["max_positions"] == 2
    assert result["account"]["max_position_pct"] == 0.5
    assert result["account"]["max_total_exposure"] == 0.95
    assert result["account"]["max_exposure_seen"] <= 0.95
    assert result["metrics"]["cash"] >= 0
    assert result["metrics"]["final_equity"] > 0



def test_significance_clusters_trades_by_exit_day():
    trades = pd.DataFrame([
        {"ret": 0.01, "exit_time": "2026-01-05 10:00:00"},
        {"ret": 0.03, "exit_time": "2026-01-05 11:00:00"},
        {"ret": -0.02, "exit_time": "2026-01-06 10:00:00"},
    ])
    result = portfolio._significance(trades)

    assert result["n"] == 3
    assert result["clusters"] == 2
    assert result["cluster_mean_ret"] == 0.0
    assert result["t_stat"] == 0.0
    assert result["p_value"] == 0.5
    assert "样本偏少" in result["verdict"]



def test_portfolio_keeps_position_open_if_final_bar_is_not_tradable(monkeypatch):
    monkeypatch.setattr(portfolio, "build_signals", _fake_signals)
    monkeypatch.setattr(
        portfolio, "_halt_mask",
        lambda df: pd.Series([True] * (len(df) - 1) + [False]),
    )
    result = portfolio.run_portfolio(
        dfs={"110001": _bars("110001"), "110002": _bars("110002")},
        p=type("Params", (), {"stop_loss": 0.5, "take_profit": 0.0})(),
        market_mode="off", cash=10_000, sh_index=None, cyb_index=None,
        bars_per_year=252, max_positions=1,
        max_position_pct=0.5, max_total_exposure=0.95,
    )

    assert result["account"]["open_positions"] == 1
    assert len(result["account"]["open_holdings"]) == 1
    assert result["trades"] == []
    assert result["metrics"]["final_equity"] > 0


def test_portfolio_limits_equity_timeline_to_requested_backtest_range(monkeypatch):
    monkeypatch.setattr(portfolio, "build_signals", _fake_signals)
    result = portfolio.run_portfolio(
        dfs={"110001": _bars("110001"), "110002": _bars("110002")},
        p=type("Params", (), {"stop_loss": 0.5, "take_profit": 0.0})(),
        market_mode="off", cash=10_000, sh_index=None, cyb_index=None,
        bars_per_year=252, max_positions=1,
        max_position_pct=0.5, max_total_exposure=0.95,
        start_date="2026-01-07", end_date="2026-01-08",
    )
    times = result["equity"]["times"]
    assert len(times) == 2
    assert str(times[0])[:10] == "2026-01-07"
    assert str(times[-1])[:10] == "2026-01-08"


def test_entry_signal_at_close_executes_at_next_bar_open(monkeypatch):
    result = _run(monkeypatch, max_positions=1)
    assert len(result["trades"]) == 1
    assert str(result["trades"][0]["entry_time"])[:10] == "2026-01-06"
    assert result["metrics"]["execution_model"]["signal_confirmation"] == "bar_close"
    assert result["metrics"]["execution_model"]["entry_execution"] == "next_available_tradable_bar_open"


def test_open_gap_at_convertible_bond_halt_threshold_is_not_filled():
    frame = pd.DataFrame({
        "date": pd.to_datetime(["2026-01-05", "2026-01-06", "2026-01-07"]),
        "open": [100.0, 120.0, 121.0],
        "high": [101.0, 122.0, 123.0],
        "low": [99.0, 119.0, 120.0],
        "close": [100.0, 121.0, 122.0],
        "volume": [1000.0, 1000.0, 1000.0],
    })
    mask = portfolio._open_fill_mask(frame)
    assert mask.tolist() == [True, False, True]


def test_execution_report_discloses_partial_fills_are_not_modeled(monkeypatch):
    result = _run(monkeypatch, max_positions=1)
    execution = result["account"]["execution_model"]
    assert execution["partial_fills"] == "not_modeled"
    assert execution["volume_participation"] == "not_modeled_volume_unit_requires_validation"


def test_dynamic_universe_membership_controls_entries_and_forces_next_open_exit(monkeypatch):
    monkeypatch.setattr(portfolio, "build_signals", _fake_signals)
    dfs = {"110001": _bars("110001"), "110002": _bars("110002")}
    membership = {
        "2026-01-05": {"110001", "110002"},
        "2026-01-06": {"110002"},
        "2026-01-07": {"110002"},
        "2026-01-08": {"110002"},
        "2026-01-09": {"110002"},
    }
    result = portfolio.run_portfolio(
        dfs=dfs, p=type("Params", (), {"stop_loss": 0.5, "take_profit": 0.0})(),
        market_mode="off", cash=10_000, sh_index=None, cyb_index=None,
        bars_per_year=252, max_positions=2, max_position_pct=0.5,
        max_total_exposure=0.95, universe_membership=membership,
    )
    removed = [trade for trade in result["trades"]
               if trade["code"] == "110001" and trade["reason"] == "universe_removed"]
    assert len(removed) == 1
    assert str(removed[0]["entry_time"])[:10] == "2026-01-06"
    assert str(removed[0]["exit_time"])[:10] == "2026-01-07"
    assert result["universe_model"] == "daily_historical_snapshots"


def test_dynamic_universe_rejects_missing_daily_snapshot(monkeypatch):
    monkeypatch.setattr(portfolio, "build_signals", _fake_signals)
    with pytest.raises(ValueError, match="缺少 2026-01-06"):
        portfolio.run_portfolio(
            dfs={"110001": _bars("110001"), "110002": _bars("110002")},
            p=type("Params", (), {"stop_loss": 0.5, "take_profit": 0.0})(),
            market_mode="off", cash=10_000, sh_index=None, cyb_index=None,
            bars_per_year=252, max_positions=2, max_position_pct=0.5,
            max_total_exposure=0.95,
            universe_membership={"2026-01-05": {"110001", "110002"}},
        )


def test_zero_or_missing_volume_is_not_assumed_executable():
    frame = pd.DataFrame({
        "date": pd.to_datetime(["2026-01-05", "2026-01-06", "2026-01-07"]),
        "open": [100.0, 101.0, 102.0],
        "high": [101.0, 102.0, 103.0],
        "low": [99.0, 100.0, 101.0],
        "close": [100.0, 101.0, 102.0],
        "volume": [1000.0, 0.0, None],
    })
    assert portfolio._open_fill_mask(frame).tolist() == [True, False, False]


def test_zero_volume_signal_bar_does_not_create_pending_entry(monkeypatch):
    monkeypatch.setattr(portfolio, "build_signals", _fake_signals)
    first = _bars("110001")
    first.loc[0, "volume"] = 0
    second = _bars("110002")
    result = portfolio.run_portfolio(
        dfs={"110001": first, "110002": second},
        p=type("Params", (), {"stop_loss": 0.5, "take_profit": 0.0})(),
        market_mode="off", cash=10_000, sh_index=None, cyb_index=None,
        bars_per_year=252, max_positions=2, max_position_pct=0.5,
        max_total_exposure=0.95,
    )
    assert all(trade["code"] != "110001" for trade in result["trades"])
