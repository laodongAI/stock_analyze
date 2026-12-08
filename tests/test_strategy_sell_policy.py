from __future__ import annotations

import sqlite3
from dataclasses import asdict

import pytest

from stock_analysis import strategy_repository as repo
from stock_analysis.strategy_domain import StrategyKind, StrategyLifecycle, StrategyVersion
from stock_analysis.strategy_set_presets import AccountParams
from stock_analysis.strategy_set_rules import RuleParams
from stock_analysis.strategy_sell_policy import MacdSellPolicy, compile_sell_policy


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
