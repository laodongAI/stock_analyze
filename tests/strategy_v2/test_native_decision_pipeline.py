from backend.strategy_v2.application.native_decision_pipeline import evaluate_native_strategy_decision
from backend.strategy_v2.application.v1_native_migration import build_contract
from backend.strategy_v2.application.selection_scoring import rank_candidates
from stock_analysis.strategy_set_presets import PRESETS


def _contracts():
    preset = PRESETS[0]
    return {kind: build_contract(preset, kind) for kind in ("selection", "buy", "sell", "risk")}


def _candidates(contracts, count=10):
    factors = [item["factor"] for item in contracts["selection"]["score_factors"]]
    return [{
        "symbol": f"123{i:03d}", "amount": 30_000_000 + i,
        "history_days": 10,
        "factor_values": {factor: float(i + index) for index, factor in enumerate(factors)},
    } for i in range(count)]


def test_native_pipeline_blocks_when_top_ten_cannot_be_formed():
    contracts = _contracts()
    result = evaluate_native_strategy_decision(
        contracts, _candidates(contracts, 9), symbol="123000",
        snapshot_id="snap-1", features={}, state={"has_position": False},
        risk_state={},
    )
    assert result["action"] == "BLOCKED"
    assert result["reason_code"] == "SELECTION_POOL_NOT_READY"
    assert result["selection"]["selected_count"] == 0


def test_native_pipeline_routes_existing_position_to_risk_exit_before_selection():
    contracts = _contracts()
    result = evaluate_native_strategy_decision(
        contracts, [], symbol="123000", snapshot_id="snap-2",
        features={}, state={"has_position": True, "unrealized_pnl_pct": -3.0, "hold_bars": 1},
        risk_state={"stop_triggered": True},
    )
    assert result["action"] == "EXIT"
    assert result["reason_code"] == "RISK_POLICY_EMERGENCY_EXIT"


def test_native_pipeline_blocks_selected_candidate_when_risk_state_is_incomplete():
    contracts = _contracts()
    candidates = _candidates(contracts, 10)
    selected = rank_candidates(contracts["selection"], candidates, snapshot_id="snap-3").selected[0]
    result = evaluate_native_strategy_decision(
        contracts, candidates, symbol=selected["symbol"], snapshot_id="snap-3",
        features={}, state={"has_position": False, "filled_stage": 0},
        risk_state={},
    )
    assert result["action"] == "BLOCKED"
    assert result["reason_code"] == "RISK_POLICY_BLOCKED"
