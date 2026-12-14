from backend.strategy_v2.application.entry_exit_evaluators import (
    evaluate_entry_state,
    evaluate_exit_state,
)
from backend.strategy_v2.application.v1_native_migration import build_contract
from stock_analysis.strategy_set_presets import PRESETS


def test_entry_evaluator_rejects_pre_phase_until_forming_bar_contract_exists():
    contract = build_contract(PRESETS[0], "buy")
    features = {
        "phase": "PRE",
        "__meta__": {
            "closed_bar": True, "fresh": True, "validity": "valid",
            "warmup_complete": True, "source": "fixture", "source_revision": "r1",
            "price_basis": "raw", "timeframe": "5m",
            "bar_timestamp": "2026-12-14T10:00:00+08:00",
            "as_of": "2026-12-14T10:00:00+08:00",
            "feature_validity": {"phase": True}, "feature_fresh": {"phase": True},
            "feature_warmup_complete": {"phase": True},
        },
    }
    result = evaluate_entry_state(contract, features, {"filled_stage": 0})
    assert result["action"] == "BLOCKED"
    assert result["reason"] == "pre_forming_15m_not_supported"


def test_exit_evaluator_hard_stop_precedes_discretionary_features_and_allows_reduction():
    contract = build_contract(PRESETS[0], "sell")
    features = {
        "mod": 600,
        "__meta__": {
            "closed_bar": True, "fresh": True, "validity": "valid",
            "warmup_complete": True, "source": "fixture", "source_revision": "r1",
            "price_basis": "raw", "timeframe": "5m",
            "bar_timestamp": "2026-12-14T10:00:00+08:00",
            "as_of": "2026-12-14T10:00:00+08:00",
            "feature_validity": {"mod": True}, "feature_fresh": {"mod": True},
            "feature_warmup_complete": {"mod": True},
        },
    }
    result = evaluate_exit_state(
        contract, features, {"has_position": True, "unrealized_pnl_pct": -2.0, "hold_bars": 1}
    )
    assert result["action"] == "EXIT"
    assert result["reason_code"] == "HARD_STOP"


def test_exit_evaluator_never_requires_market_data_to_hold_when_flat():
    contract = build_contract(PRESETS[0], "sell")
    result = evaluate_exit_state(contract, {}, {"has_position": False})
    assert result == {"action": "HOLD", "reason_code": "NO_POSITION"}
