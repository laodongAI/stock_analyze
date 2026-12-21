from __future__ import annotations

from datetime import datetime, timezone

import pytest

from backend.strategy_v2.application.multi_timeframe_reversal import (
    apply_reversal_fill,
    scale_reversal_entry_quantity,
    reversal_exit_quantity,
    evaluate_reversal_entry,
    evaluate_reversal_exit,
    reversal_selection_factors,
)


def _features(**overrides):
    values = {
        "macd_hist_5m": -0.02, "prev_macd_hist_5m": -0.08,
        "macd_dif_5m": -0.01, "macd_dea_5m": -0.03,
        "prev_macd_dif_5m": -0.05, "prev_macd_dea_5m": -0.04,
        "macd_hist_15m": -0.10, "prev_macd_hist_15m": -0.15,
        "macd_dif_15m": -0.08, "macd_dea_15m": -0.10,
        "prev_macd_dif_15m": -0.12, "prev_macd_dea_15m": -0.11,
        "macd_hist_30m": -0.05, "macd_dif_30m": -0.04, "macd_dea_30m": -0.03,
        "macd_hist_60m": 0.03, "macd_dif_60m": 0.05, "macd_dea_60m": 0.02,
        "volume_ratio_same_slot_5m": 1.6,
        "support_distance_pct_5m": 0.006,
        "resistance_distance_pct_5m": 0.025,
        "risk_reward_to_resistance_5m": 2.2,
        "support_price_5m": 100.0,
        "close_5m": 101.0, "low_5m": 100.2,
        "volume_profile_support_5m": 100.0,
        "volume_profile_resistance_5m": 103.0,
        "volume_profile_support_distance_pct_5m": 0.005,
        "volume_profile_resistance_distance_pct_5m": 0.02,
        "support_touch_count_5m": 3.0, "resistance_touch_count_5m": 2.0,
        "close": 101.0,
    }
    values.update(overrides)
    stamp = datetime(2026, 12, 21, 2, 0, tzinfo=timezone.utc).isoformat()
    values["__meta__"] = {
        "closed_bar": True, "fresh": True, "validity": "valid",
        "warmup_complete": True, "source": "test-provider",
        "source_revision": "fixture-r1", "price_basis": "raw",
        "timeframe": "5m", "bar_timestamp": stamp, "as_of": stamp,
        "feature_validity": {key: True for key in values if key != "__meta__"},
        "feature_fresh": {key: True for key in values if key != "__meta__"},
        "feature_warmup_complete": {key: True for key in values if key != "__meta__"},
    }
    return values


def _buy_contract():
    return {"parameters": {
        "early_volume_ratio_min": 1.15,
        "max_support_distance_pct": 0.015,
        "min_resistance_space_pct": 0.01,
        "min_reward_risk": 1.5,
        "trial_exposure_pct": 10.0,
        "confirmed_exposure_pct": 20.0,
        "full_exposure_pct": 30.0,
    }}


def test_5m_early_reversal_opens_only_small_trial_even_when_30m_is_headwind():
    features = _features(
        macd_hist_30m=-0.1, macd_dif_30m=-0.2, macd_dea_30m=-0.1,
        macd_hist_60m=-0.2, macd_dif_60m=-0.3, macd_dea_60m=-0.1,
    )
    result = evaluate_reversal_entry(_buy_contract(), features, {"filled_stage": 0})
    assert result["action"] == "BUY"
    assert result["phase"] == "EARLY_REVERSAL"
    assert result["target_exposure_pct"] == 10.0
    assert result["requested_stage"] == 1
    assert result["trend_grade"] == "HEADWIND"


def test_15m_confirmation_allows_second_tranche_but_does_not_mark_it_filled():
    features = _features(
        macd_hist_15m=0.03, prev_macd_hist_15m=-0.01,
        macd_dif_15m=0.05, macd_dea_15m=0.02,
    )
    result = evaluate_reversal_entry(
        _buy_contract(), features,
        {"filled_stage": 1, "filled_exposure_pct": 10.0},
    )
    assert result["action"] == "BUY"
    assert result["phase"] == "CONFIRMED_15M"
    assert result["target_exposure_pct"] == 20.0
    assert result["requested_add_exposure_pct"] == 10.0
    assert result["requested_stage"] == 2


def test_completed_5m_support_retest_allows_final_add_only_after_second_tranche_fill():
    result = evaluate_reversal_entry(
        _buy_contract(),
        _features(macd_hist_15m=0.03, prev_macd_hist_15m=-0.01,
                  macd_dif_15m=0.05, macd_dea_15m=0.02),
        {"filled_stage": 2, "filled_exposure_pct": 20.0},
    )
    assert result["action"] == "BUY"
    assert result["reason_code"] == "PULLBACK_HOLD_ADD"
    assert result["requested_stage"] == 3
    assert result["target_exposure_pct"] <= 30.0


def test_15m_confirmation_waits_if_histogram_is_still_negative():
    result = evaluate_reversal_entry(
        _buy_contract(), _features(),
        {"filled_stage": 1, "filled_exposure_pct": 10.0},
    )
    assert result["action"] == "HOLD"
    assert result["reason_code"] == "WAIT_15M_CONFIRMATION"


def test_missing_volume_evidence_blocks_new_entry_instead_of_becoming_zero():
    features = _features()
    features["__meta__"]["feature_validity"]["volume_ratio_same_slot_5m"] = False
    result = evaluate_reversal_entry(_buy_contract(), features, {"filled_stage": 0})
    assert result["action"] == "BLOCKED"
    assert result["reason_code"] == "REVERSAL_ENTRY_DATA_BLOCKED"


def test_reversal_lifecycle_advances_only_after_confirmed_fill():
    state = {"filled_stage": 0, "filled_exposure_pct": 0.0}
    partial = apply_reversal_fill(state, side="BUY", filled_exposure_pct=5.0, requested_stage=1)
    assert partial["filled_stage"] == 0
    assert partial["filled_exposure_pct"] == 5.0
    complete = apply_reversal_fill(partial, side="BUY", filled_exposure_pct=5.0, requested_stage=1)
    assert complete["filled_stage"] == 1
    assert complete["filled_exposure_pct"] == 10.0
    with pytest.raises(ValueError, match="next lifecycle stage"):
        apply_reversal_fill(complete, side="BUY", filled_exposure_pct=30.0, requested_stage=3)


def test_hard_risk_exit_precedes_missing_market_features():
    result = evaluate_reversal_exit(
        {"parameters": {"max_trade_loss_pct": 2.0}}, {},
        {"has_position": True}, {"stop_triggered": True},
    )
    assert result["action"] == "EXIT"
    assert result["priority"] == 1


def test_support_break_exits_before_discretionary_macd_logic():
    features = _features(close_5m=99.0)
    result = evaluate_reversal_exit(
        {"parameters": {}}, features, {"has_position": True},
        {"unrealized_pnl_pct": -0.2},
    )
    assert result["action"] == "EXIT"
    assert result["reason_code"] == "SUPPORT_STRUCTURE_BROKEN"
    assert result["priority"] == 2


def test_5m_dead_cross_trims_first_and_exits_after_first_trim_fill():
    features = _features(
        macd_dif_5m=-0.05, macd_dea_5m=-0.02,
        prev_macd_dif_5m=-0.01, prev_macd_dea_5m=-0.03,
    )
    contract = {"parameters": {"first_exit_ratio": 0.5}}
    first = evaluate_reversal_exit(contract, features, {"has_position": True}, {})
    assert first["action"] == "REDUCE"
    assert first["exit_ratio"] == 0.5
    second = evaluate_reversal_exit(
        contract, features, {"has_position": True, "first_exit_filled": True}, {},
    )
    assert second["action"] == "EXIT"
    assert second["exit_ratio"] == 1.0


def test_selection_factor_extraction_keeps_missing_evidence_as_none():
    factors = reversal_selection_factors(_features())
    assert factors["same_slot_volume_5m"] == 1.6
    assert factors["support_proximity_5m"] == -0.006
    assert factors["support_touch_strength_5m"] == 0.6
    assert factors["resistance_touch_penalty_5m"] == -0.4
    features = _features()
    features["__meta__"]["feature_fresh"]["volume_ratio_same_slot_5m"] = False
    assert reversal_selection_factors(features)["same_slot_volume_5m"] is None



def test_four_strategy_json_assets_pass_static_expression_and_native_contract_validation():
    from pathlib import Path

    from backend.strategy_v2.application.strategy_file_import import load_strategy_document
    from backend.strategy_v2.domain.strategy_contracts import validate_native_contract

    root = Path(__file__).resolve().parents[2]
    document, digest = load_strategy_document(root / "strategy_data" / "v2" / "strategies.json")
    assert len(digest) == 64
    assert {item["strategy_type"] for item in document["strategies"]} == {
        "selection", "buy", "sell", "risk",
    }
    for item in document["strategies"]:
        report = item["validation"]
        assert report["valid"] is True
        contract = item["metadata"]["native_contract"]
        assert validate_native_contract(item["strategy_type"], contract)["valid"] is True
        assert item["metadata"]["native_evaluator_ready"] is False
        assert contract["parity"]["status"] == "not_proven"


def test_four_strategy_expression_dependencies_include_all_decision_timeframes():
    from pathlib import Path

    from backend.strategy_v2.application.strategy_file_import import load_strategy_document

    root = Path(__file__).resolve().parents[2]
    document, _ = load_strategy_document(root / "strategy_data" / "v2" / "strategies.json")
    buy = next(item for item in document["strategies"] if item["strategy_type"] == "buy")
    required = set(buy["validation"]["required_timeframes"])
    assert {"5m", "15m", "30m", "60m"}.issubset(required)
    assert "close_5m" in buy["validation"]["feature_dependencies"]



def test_native_pipeline_allows_confirmed_addon_after_exit_evaluator_holds():
    from backend.strategy_v2.application.native_decision_pipeline import evaluate_native_strategy_decision

    buy_features = _features(
        macd_hist_15m=0.03, prev_macd_hist_15m=-0.01,
        macd_dif_15m=0.05, macd_dea_15m=0.02,
    )
    contracts = {
        "selection": {
            "target_count": 1, "min_count": 1, "max_count": 1,
            "filters": {"min_amount": 1, "min_hist_days": 1},
            "score_factors": [{"factor": "same_slot_volume_5m", "weight": 1.0}],
            "required_factor_evidence": ["same_slot_volume_5m"],
        },
        "buy": {"multi_timeframe_reversal": _buy_contract()},
        "sell": {"multi_timeframe_reversal": {"parameters": {
            "max_trade_loss_pct": 2.0, "first_exit_ratio": 0.5,
        }}},
        "risk": {"limits": {
            "max_trade_loss_pct": 2.0, "max_single_position_pct": 30.0,
            "max_total_exposure_pct": 80.0, "max_participation": 0.05,
            "max_daily_loss_pct": 3.0, "order_valid_minutes": 5, "lot_size": 10,
        }},
    }
    candidate = {
        "symbol": "123001", "amount": 100.0, "history_days": 20,
        "reversal_features": _features(),
    }
    result = evaluate_native_strategy_decision(
        contracts, [candidate], symbol="123001", snapshot_id="market-snap",
        features=buy_features,
        state={"has_position": True, "filled_stage": 1, "filled_exposure_pct": 10.0},
        risk_state={
            "estimated_loss_pct": 1.0, "single_bond_position_pct": 10.0,
            "total_position_pct": 10.0, "participation_rate": 0.05,
            "daily_loss_pct": 0.0, "available_cash": 1000.0,
            "unrealized_pnl_pct": 0.0,
        },
    )
    assert result["action"] == "BUY"
    assert result["entry"]["reason_code"] == "15M_REVERSAL_CONFIRMED_ADD"
    assert result["entry"]["requested_add_exposure_pct"] == 10.0



def test_order_quantity_helpers_scale_entries_and_respect_convertible_bond_lots():
    assert scale_reversal_entry_quantity(
        300, requested_add_exposure_pct=10, current_exposure_pct=0,
        single_bond_limit_pct=30,
    ) == 100
    assert scale_reversal_entry_quantity(
        300, requested_add_exposure_pct=10, current_exposure_pct=10,
        single_bond_limit_pct=30,
    ) == 150
    assert scale_reversal_entry_quantity(
        300, requested_add_exposure_pct=10, current_exposure_pct=20,
        single_bond_limit_pct=30,
    ) == 300
    assert scale_reversal_entry_quantity(
        300, requested_add_exposure_pct=11, current_exposure_pct=20,
        single_bond_limit_pct=30,
    ) == 0
    assert scale_reversal_entry_quantity(
        20, requested_add_exposure_pct=10, current_exposure_pct=0,
        single_bond_limit_pct=30,
    ) == 0
    assert reversal_exit_quantity(100, exit_ratio=0.5) == 50
    assert reversal_exit_quantity(30, exit_ratio=0.5) == 10
    assert reversal_exit_quantity(10, exit_ratio=0.5) == 10
