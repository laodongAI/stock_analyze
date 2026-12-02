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
    assert target_position_ratio({"stage": "add_30pct"}, 0.0) == 0.2
    assert target_position_ratio({"stage": "add_50pct"}, 0.0) == 0.2
    assert target_position_ratio({"stage": "add_30pct"}, 0.2) == 0.5
    assert target_position_ratio({"stage": "add_50pct"}, 0.5) == 1.0
    assert target_position_ratio({"stage": "add_50pct"}, 1.0) == 1.0



def test_strategy_runtime_blocks_buy_when_growth_index_gate_is_not_confirmed(monkeypatch):
    import pandas as pd
    from stock_analysis import paper_strategy_runtime as runtime
    from stock_analysis import paper_market_regime, strategy_fusion

    bond = _bars(90)
    market = pd.DataFrame({
        "datetime": pd.date_range("2026-12-03 09:30", periods=40, freq="15min"),
        "close": [100.0] * 40, "volume": [100.0] * 40,
    })
    market5 = pd.DataFrame({
        "datetime": pd.date_range("2026-12-03 09:30", periods=40, freq="5min"),
        "close": [100.0] * 40, "volume": [100.0] * 40,
    })
    monkeypatch.setattr(
        runtime, "evaluate_intraday",
        lambda *args, **kwargs: {"action": "BUY", "stage": "probe_20pct",
                                  "score": 0.2, "reason": "behavior buy",
                                  "evidence": {}},
    )
    monkeypatch.setattr(
        strategy_fusion, "build_fusion_signals",
        lambda *args, **kwargs: {
            "entry": pd.Series([True]), "exit_sig": pd.Series([False]),
            "score": pd.Series([0.8]),
        },
    )
    monkeypatch.setattr(
        paper_market_regime, "evaluate_growth_index_regime",
        lambda *args, **kwargs: {"available": True, "buy_environment": False,
                                 "reason": "index gate closed"},
    )
    decision = runtime.evaluate_paper_strategy(
        bond, pd.Timestamp("2026-12-03 12:00"),
        market_5m=market5, market_15m=market,
        strategy_config={"entry": {}},
    )
    assert decision["action"] == "HOLD"
    assert "index gate closed" in decision["reason"]


def test_strategy_runtime_uses_fusion_entry_gate(monkeypatch):
    import pandas as pd
    from stock_analysis import paper_strategy_runtime as runtime
    from stock_analysis import paper_market_regime, strategy_fusion

    bond = _bars(90)
    market15 = pd.DataFrame({
        "datetime": pd.date_range("2026-12-03 09:30", periods=40, freq="15min"),
        "close": [100.0] * 40, "volume": [100.0] * 40,
    })
    market5 = pd.DataFrame({
        "datetime": pd.date_range("2026-12-03 09:30", periods=40, freq="5min"),
        "close": [100.0] * 40, "volume": [100.0] * 40,
    })
    monkeypatch.setattr(
        runtime, "evaluate_intraday",
        lambda *args, **kwargs: {"action": "BUY", "stage": "probe_20pct",
                                  "score": 0.2, "reason": "behavior buy",
                                  "evidence": {}},
    )
    monkeypatch.setattr(
        strategy_fusion, "build_fusion_signals",
        lambda *args, **kwargs: {
            "entry": pd.Series([False]), "exit_sig": pd.Series([False]),
            "score": pd.Series([0.1]),
        },
    )
    monkeypatch.setattr(
        paper_market_regime, "evaluate_growth_index_regime",
        lambda *args, **kwargs: {"available": True, "buy_environment": True,
                                 "reason": "index gate open"},
    )
    decision = runtime.evaluate_paper_strategy(
        bond, pd.Timestamp("2026-12-03 12:00"),
        market_5m=market5, market_15m=market15,
        strategy_config={"entry": {}},
    )
    assert decision["action"] == "HOLD"
    assert "融合策略入场条件未确认" in decision["reason"]
