from backend.strategy_v2.application.risk_policy import evaluate_risk_policy
from backend.strategy_v2.application.v1_native_migration import build_contract
from backend.strategy_v2.domain.strategy_contracts import validate_native_contract
from stock_analysis.strategy_set_presets import PRESETS


def test_risk_policy_blocks_missing_state_and_exposes_blockers():
    contract = build_contract(PRESETS[0], "risk")
    assert validate_native_contract("risk", contract)["valid"] is True
    result = evaluate_risk_policy(contract, {}, has_position=False).as_dict()
    assert result["approved_for_entry"] is False
    assert result["force_exit"] is False
    assert {item["field"] for item in result["blockers"]} >= {
        "estimated_loss_pct", "single_bond_position_pct",
        "total_position_pct", "participation_rate",
    }


def test_risk_policy_forces_exit_at_trade_loss_but_never_blocks_reduction():
    contract = build_contract(PRESETS[0], "risk")
    limits = contract["limits"]
    result = evaluate_risk_policy(contract, {
        "estimated_loss_pct": limits["max_trade_loss_pct"],
        "single_bond_position_pct": 10.0,
        "total_position_pct": 20.0,
        "participation_rate": 0.01,
        "available_cash": 10000,
    }, has_position=True).as_dict()
    assert result["approved_for_entry"] is False
    assert result["force_exit"] is True
    assert result["allow_risk_reduction"] is True



def test_daily_loss_gate_blocks_at_the_exact_circuit_threshold():
    contract = build_contract(PRESETS[0], "risk")
    limits = contract["limits"]
    state = {
        "estimated_loss_pct": 0.0,
        "single_bond_position_pct": 0.0,
        "total_position_pct": 0.0,
        "participation_rate": 0.01,
        "daily_loss_pct": limits["max_daily_loss_pct"],
        "available_cash": 10000,
    }
    result = evaluate_risk_policy(contract, state, has_position=False).as_dict()
    assert result["approved_for_entry"] is False
    assert any(item["field"] == "daily_loss_pct" for item in result["blockers"])
