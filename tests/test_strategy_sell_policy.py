from __future__ import annotations

import pytest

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
