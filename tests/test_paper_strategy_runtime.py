import pandas as pd

from stock_analysis.paper_strategy_runtime import (
    evaluate_paper_strategy,
    iter_historical_decisions,
)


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


def test_shared_runtime_fails_closed_when_indicator_history_is_short():
    bars = _bars(60)
    decision = evaluate_paper_strategy(
        bars, pd.Timestamp("2026-12-03 10:31")
    )
    assert decision["action"] == "HOLD"
    assert decision["stage"] == "data_blocked"
    assert decision["runtime"]["data_mode"] == "shared_causal_runtime"


def test_historical_replay_decision_matches_live_runtime_at_same_cutoff():
    bars = _bars(90)
    decisions = list(iter_historical_decisions(bars, step_minutes=5))
    assert decisions
    cutoff = pd.Timestamp("2026-12-03 10:56")
    expected = evaluate_paper_strategy(bars[bars.datetime < cutoff], cutoff)
    replay = decisions[-1]
    assert replay["action"] == expected["action"]
    assert replay["reason"] == expected["reason"]


def test_historical_replay_never_includes_future_bars_in_runtime_counts():
    bars = _bars(90)
    decisions = list(iter_historical_decisions(bars, step_minutes=5))
    assert decisions
    assert decisions[0]["runtime"]["bond_5m_bars"] <= 1
    assert decisions[0]["runtime"]["bond_15m_bars"] == 0



def test_staged_target_ratio_is_incremental_and_shared():
    from stock_analysis.paper_strategy_runtime import target_position_ratio

    assert target_position_ratio({"stage": "probe_20pct"}, 0.0) == 0.2
    assert target_position_ratio({"stage": "add_30pct"}, 0.2) == 0.5
    assert target_position_ratio({"stage": "add_50pct"}, 0.5) == 1.0
    assert target_position_ratio({"stage": "add_50pct"}, 1.0) == 1.0
