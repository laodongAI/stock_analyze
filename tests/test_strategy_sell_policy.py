from __future__ import annotations

import sqlite3
from dataclasses import asdict

import pytest

from stock_analysis import strategy_repository as repo
from stock_analysis.strategy_domain import StrategyKind, StrategyLifecycle, StrategyVersion
from stock_analysis.strategy_set_presets import AccountParams
from stock_analysis.strategy_set_rules import RuleParams
from stock_analysis.strategy_sell_policy import (
    MacdSellPolicy, compile_sell_policy, evaluate_macd_exit, macd_exit_snapshot,
)


def test_default_macd_sell_policy_is_valid_and_serializable():
    policy = MacdSellPolicy.from_dict({})
    payload = policy.to_dict()
    assert payload["execution_timeframe"] == "5m"
    assert payload["trend_timeframe"] == "30m"
    assert payload["first_exit_on_dead_cross"] == "half"
    assert payload["first_exit_ratio"] == 0.5
    assert payload["stop_loss_pct"] == 2.0


@pytest.mark.parametrize("payload", [
    {"macd_fast": 26, "macd_slow": 12},
    {"first_exit_on_dead_cross": "quarter"},
    {"first_exit_ratio": 0},
    {"stop_loss_pct": 2.01},
    {"trend_timeframe": "15m"},
    {"profit_protection": "guaranteed_profit"},
    {"trailing_drawdown_pct": 5.1},
])
def test_invalid_macd_sell_policy_is_rejected(payload):
    with pytest.raises(ValueError):
        MacdSellPolicy.from_dict(payload)


def test_all_exit_requires_full_exit_ratio():
    with pytest.raises(ValueError, match="first_exit_ratio必须为1"):
        MacdSellPolicy.from_dict({
            "first_exit_on_dead_cross": "all",
            "first_exit_ratio": 0.5,
        })


def test_compile_sell_policy_requires_versioned_policy_definition():
    policy = compile_sell_policy({
        "macd_exit_policy": {
            "first_exit_on_dead_cross": "half",
            "remaining_exit_confirmation": "either",
        }
    })
    assert policy.remaining_exit_confirmation == "either"
    with pytest.raises(ValueError, match="缺少macd_exit_policy"):
        compile_sell_policy({"legacy_rules_snapshot": {}})



@pytest.fixture
def memory_store(monkeypatch):
    conn = sqlite3.connect(":memory:")
    monkeypatch.setattr(repo.store, "connect", lambda: conn)
    yield conn
    conn.close()


def test_four_part_compiler_keeps_versioned_sell_policy_and_lineage(memory_store):
    from stock_analysis import strategy_combo_adapter

    legacy_id = "sell-policy-fixture"
    legacy_rules = RuleParams().to_dict()
    account = asdict(AccountParams())
    definitions = {
        "selection": {
            "legacy_source": "strategy_set_presets", "legacy_strategy_id": legacy_id,
            "legacy_version": 1, "target_count": 10,
            "selection": {"min_amount": 0, "min_hist_days": 0, "weights": {}},
            "selection_rules": {"weights": {}},
        },
        "buy": {
            "legacy_source": "strategy_set_presets", "legacy_strategy_id": legacy_id,
            "legacy_version": 1, "legacy_rules_snapshot": legacy_rules,
        },
        "sell": {
            "legacy_source": "strategy_set_presets", "legacy_strategy_id": legacy_id,
            "legacy_version": 1, "legacy_rules_snapshot": legacy_rules,
            "macd_exit_policy": MacdSellPolicy().to_dict(),
        },
        "risk": {
            "legacy_source": "strategy_set_presets", "legacy_strategy_id": legacy_id,
            "legacy_version": 1, "account": account, "risk_rules": {},
        },
    }
    refs = {}
    for kind, definition in definitions.items():
        strategy_id = f"fixture.{kind}"
        repo.create_version(
            StrategyVersion(
                strategy_id=strategy_id, version=1, kind=StrategyKind(kind),
                lifecycle=StrategyLifecycle.BACKTEST_VALIDATED,
                definition=definition,
            ),
            kind, actor="test",
        )
        refs[kind] = {"strategy_id": strategy_id, "version": 1}
    repo.create_four_part_combination_version(
        "fixture.combo", "测试组合", "", 1, refs,
        {"initial_cash": 100000, "max_single_position_pct": 15,
         "max_total_exposure_pct": 60, "max_trade_loss_pct": 2,
         "max_drawdown_pct": 8}, actor="test",
    )
    memory_store.execute(
        "UPDATE strategy_definition_version SET lifecycle=? WHERE strategy_id=? AND version=1",
        (StrategyLifecycle.PAPER_VALIDATING.value, "fixture.combo"),
    )
    compiled = strategy_combo_adapter.compile_four_part_combination("fixture.combo", 1)
    assert compiled.sell_policy is not None
    assert compiled.sell_policy.first_exit_on_dead_cross == "half"
    assert compiled.execution_ready is False



def _snapshot(**overrides):
    base = {
        "ready": True, "dif5": -0.02, "dea5": -0.01,
        "prev_dif5": 0.01, "prev_dea5": 0.0, "hist5": -0.02, "j": 95.0,
        "trend_ready": True, "dif30": 0.1, "dea30": 0.05,
        "prev_dif30": 0.12, "prev_dea30": 0.04,
        "hist30": 0.02, "prev_hist30": 0.03,
    }
    return {**base, **overrides}


def test_first_5m_dead_cross_only_reduces_half_and_does_not_advance_state():
    policy = MacdSellPolicy()
    result = evaluate_macd_exit(
        policy, _snapshot(), {}, avg_entry_price=120, close=125, peak_close=126,
    )
    assert result["action"] == "exit_partial"
    assert result["fraction"] == 0.5
    assert result["stage"] == "first_partial"
    assert result["state"] == {}


def test_kdj_confirmation_can_filter_first_dead_cross():
    policy = MacdSellPolicy(use_kdj_confirmation=True, kdj_overbought_j=80)
    result = evaluate_macd_exit(
        policy, _snapshot(j=55), {}, avg_entry_price=120, close=125, peak_close=126,
    )
    assert result["action"] == "hold"


def test_remaining_position_waits_for_30m_confirmation():
    policy = MacdSellPolicy(profit_protection="none")
    state = {"first_exit_done": True, "peak_after_first_exit": 126}
    no_confirm = evaluate_macd_exit(
        policy, _snapshot(), state, avg_entry_price=120, close=124, peak_close=126,
    )
    assert no_confirm["action"] == "hold"
    confirm = evaluate_macd_exit(
        policy, _snapshot(dif30=0.01, dea30=0.02, prev_dif30=0.03, prev_dea30=0.02),
        state, avg_entry_price=120, close=124, peak_close=126,
    )
    assert confirm["action"] == "exit_all"
    assert confirm["stage"] == "trend_confirmed"


def test_break_even_and_trailing_protection_exit_remaining_position():
    break_even = evaluate_macd_exit(
        MacdSellPolicy(profit_protection="break_even_after_first_exit"),
        _snapshot(first_cross=False), {"first_exit_done": True},
        avg_entry_price=120, close=119.9, peak_close=125,
    )
    assert break_even["stage"] == "break_even_protection"
    trailing = evaluate_macd_exit(
        MacdSellPolicy(profit_protection="trailing_after_first_exit", trailing_drawdown_pct=1),
        _snapshot(first_cross=False), {"first_exit_done": True, "peak_after_first_exit": 130},
        avg_entry_price=120, close=128.5, peak_close=130,
    )
    assert trailing["stage"] == "trailing_protection"


def test_macd_snapshot_uses_only_prefix_and_waits_for_enough_history():
    import pandas as pd

    frame = pd.DataFrame({
        "dt": pd.date_range("2026-01-01 09:35", periods=20, freq="5min"),
        "high": [101 + i for i in range(20)],
        "low": [99 + i for i in range(20)],
        "close": [100 + i for i in range(20)],
    })
    result = macd_exit_snapshot(frame, 19)
    assert result["ready"] is False
    assert "历史数据不足" in result["reason"]
    # An out-of-range future row is never accessed by a valid earlier index.
    assert macd_exit_snapshot(frame, 5)["ready"] is False



def test_session_restores_first_exit_state_after_partial_fill():
    from stock_analysis.strategy_set_engine import Position, Session
    from stock_analysis.strategy_set_presets import PRESETS

    session = Session(PRESETS[0], 1, source="paper",
                      sell_policy=MacdSellPolicy(profit_protection="trailing_after_first_exit"))
    pos = Position(
        code="123001", trade_id="trade-1", quantity=50, amount=6000,
        entry_fee=1, total_entered=100, total_entry_cost=11900, total_entry_fee=2,
        realized=75, exit_fee=1.5, exit_amount=6200, exit_quantity=50,
        macd_first_exit_done=True, macd_peak_after_first_exit=125.5,
    )
    record = session._position_record(pos)
    assert record["macd_first_exit_done"] is True
    assert record["macd_peak_after_first_exit"] == 125.5
    assert record["total_entered"] == 100
    assert record["realized"] == 75
    assert record["exit_quantity"] == 50

    restored = Session(PRESETS[0], 1, source="paper",
                       sell_policy=MacdSellPolicy(profit_protection="trailing_after_first_exit"))
    restored.restore(positions=[record])
    assert restored.positions["123001"].macd_first_exit_done is True
    assert restored.positions["123001"].macd_peak_after_first_exit == 125.5
    assert restored.positions["123001"].total_entered == 100
    assert restored.positions["123001"].realized == 75
    assert restored.positions["123001"].exit_quantity == 50



def test_replay_accepts_versioned_sell_policy_mapping():
    from stock_analysis.strategy_set_engine import replay

    with pytest.raises(ValueError, match="没有可回放的转债数据"):
        replay({}, [], sell_policies={"fixture": MacdSellPolicy()})
