from backend.strategy_v2.application.entry_exit_evaluators import (
    evaluate_entry_state,
    evaluate_exit_state,
)
from backend.strategy_v2.application.v1_native_migration import build_contract
from stock_analysis.strategy_set_presets import PRESETS


def test_entry_evaluator_rejects_pre_phase_without_forming_bar_proof():
    contract = build_contract(PRESETS[0], "buy")
    features = {
        "phase": "PRE",
        "__meta__": {
            "closed_bar": True, "fresh": True, "validity": "valid",
            "warmup_complete": True, "source": "fixture", "source_revision": "r1",
            "price_basis": "raw", "timeframe": "5m",
            "bar_timestamp": "2026-12-14T10:00:00+08:00",
            "as_of": "2026-12-14T10:00:00+08:00",
            "forming_15m": False,
            "feature_validity": {"phase": True}, "feature_fresh": {"phase": True},
            "feature_warmup_complete": {"phase": True},
        },
    }
    result = evaluate_entry_state(contract, features, {"filled_stage": 0})
    assert result["action"] == "BLOCKED"
    assert result["reason"] == "pre_forming_15m_proof_missing"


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


def test_staged_macd_exit_uses_5m_arm_then_30m_confirmation():
    from datetime import datetime, timezone

    features = {
        "dif5": 0.5, "dea5": 0.6, "dif30": 0.2, "dea30": 0.1,
        "prev_dif30": 0.3, "prev_dea30": 0.2,
        "hist30": -0.05, "prev_hist30": -0.01, "close": 102.0,
        "__meta__": {
            "closed_bar": True, "fresh": True, "validity": "valid",
            "warmup_complete": True, "source": "test", "source_revision": "r1",
            "price_basis": "raw", "timeframe": "5m",
            "bar_timestamp": "2026-12-14T07:30:00+00:00",
            "as_of": "2026-12-14T07:30:00+00:00",
            "feature_validity": {key: True for key in (
                "dif5", "dea5", "dif30", "dea30", "prev_dif30",
                "prev_dea30", "hist30", "prev_hist30", "close")},
            "feature_fresh": {key: True for key in (
                "dif5", "dea5", "dif30", "dea30", "prev_dif30",
                "prev_dea30", "hist30", "prev_hist30", "close")},
            "feature_warmup_complete": {key: True for key in (
                "dif5", "dea5", "dif30", "dea30", "prev_dif30",
                "prev_dea30", "hist30", "prev_hist30", "close")},
        },
    }
    contract = {"macd_exit_policy": {
        "first_exit_on_dead_cross": "half", "first_exit_ratio": 0.5,
        "remaining_exit_confirmation": "either", "profit_protection": "none",
    }}
    first = evaluate_exit_state(contract, features, {"has_position": True})
    assert first["action"] == "REDUCE"
    assert first["exit_ratio"] == 0.5

    second = evaluate_exit_state(contract, features, {"has_position": True, "first_exit_done": True})
    assert second["action"] == "EXIT"
    assert second["reason_code"] == "MACD_30M_TREND_CONFIRMED"


def test_staged_macd_exit_does_not_advance_state_before_fill():
    features = {
        "dif5": 0.1, "dea5": 0.2,
        "__meta__": {
            "closed_bar": True, "fresh": True, "validity": "valid",
            "warmup_complete": True, "source": "test", "source_revision": "r1",
            "price_basis": "raw", "timeframe": "5m",
            "bar_timestamp": "2026-12-14T07:30:00+00:00",
            "as_of": "2026-12-14T07:30:00+00:00",
            "feature_validity": {"dif5": True, "dea5": True},
            "feature_fresh": {"dif5": True, "dea5": True},
            "feature_warmup_complete": {"dif5": True, "dea5": True},
        },
    }
    result = evaluate_exit_state(
        {"macd_exit_policy": {"first_exit_on_dead_cross": "half", "first_exit_ratio": 0.5,
                              "profit_protection": "none"}},
        features, {"has_position": True},
    )
    assert result["action"] == "REDUCE"
    assert "first_exit_done" not in result["state"]


def test_entry_evaluator_passes_pre_gate_when_forming_bar_proof_exists():
    contract = build_contract(PRESETS[0], "buy")
    features = {
        "phase": "PRE",
        "__meta__": {
            "closed_bar": True, "fresh": True, "validity": "valid",
            "warmup_complete": True, "source": "fixture", "source_revision": "r1",
            "price_basis": "raw", "timeframe": "5m",
            "bar_timestamp": "2026-12-14T10:10:00+08:00",
            "as_of": "2026-12-14T10:10:00+08:00",
            "forming_15m": True,
            "feature_validity": {"phase": True}, "feature_fresh": {"phase": True},
            "feature_warmup_complete": {"phase": True},
        },
    }
    result = evaluate_entry_state(contract, features, {"filled_stage": 0})
    assert result["action"] == "BLOCKED"
    assert result["reason"] != "pre_forming_15m_proof_missing"



def test_prior_day_morning_high_rule_matches_v1_full_exit_semantics():
    definition = PRESETS[0].to_definition()
    definition["rules"]["entry_style"] = "intraday_habit"
    definition["rules"]["take_profit_pct"] = 0.0
    definition["rules"]["exit_on_index_green"] = "off"
    preset = type(PRESETS[0]).from_definition(definition)
    contract = build_contract(preset, "sell")
    values = {
        "mod": 645, "close": 101.0, "prev_low5": 100.0,
        "idx_available": 0, "idx_regime15": "neutral",
        "j15l": 20.0, "j15l_prev": 20.0,
        "k15l": 20.0, "k15l_prev": 20.0, "d15l": 20.0, "d15l_prev": 20.0,
        "hist": 0.1, "hist_prev5": 0.1,
        "pd_late_selloff_streak": 0.0, "pd_morning_high": 1.0,
    }
    keys = list(values)
    features = {
        **values,
        "__meta__": {
            "closed_bar": True, "fresh": True, "validity": "valid",
            "warmup_complete": True, "source": "test", "source_revision": "r1",
            "price_basis": "raw", "timeframe": "5m",
            "bar_timestamp": "2026-12-14T10:45:00+08:00",
            "as_of": "2026-12-14T10:45:00+08:00",
            "feature_validity": {key: True for key in keys},
            "feature_fresh": {key: True for key in keys},
            "feature_warmup_complete": {key: True for key in keys},
        },
    }
    result = evaluate_exit_state(
        contract, features,
        {"has_position": True, "unrealized_pnl_pct": 1.0, "hold_bars": 1},
    )
    assert result["action"] == "EXIT"
    assert result["reason_code"] == "PRIOR_DAY_MORNING_HIGH"
    assert result["exit_ratio"] == 1.0
