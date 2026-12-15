from __future__ import annotations

from copy import deepcopy

from backend.strategy_v2.application.risk_policy_parity import run_risk_policy_parity


def _case():
    return {
        "v1": {
            "requested_target_quantity": 100, "current_quantity": 0,
            "price": 100.0, "equity": 100000.0, "market_value": 0.0,
            "stop_loss_pct": 0.02, "daily_realized_pnl": 0.0,
            "initial_cash": 100000.0, "max_single_position_ratio": 0.20,
            "max_total_exposure": 0.50, "max_daily_loss_ratio": 0.03,
            "max_trade_risk_ratio": 0.02, "lot_size": 10,
            "available_cash": 100000.0, "reserved_exposure": 0.0,
        },
        "v2": {
            "contract": {
                "limits": {
                    "max_trade_loss_pct": 2.0,
                    "max_single_position_pct": 20.0,
                    "max_total_exposure_pct": 50.0,
                    "max_participation": 0.10,
                    "max_daily_loss_pct": 3.0,
                },
            },
            "state": {
                "estimated_loss_pct": 1.0,
                "single_bond_position_pct": 10.0,
                "total_position_pct": 20.0,
                "participation_rate": 0.05,
                "daily_loss_pct": 0.0,
                "available_cash": 100000.0,
            },
            "has_position": False,
        },
    }


def test_real_v1_v2_risk_adapters_match_entry_approval_when_budgets_are_clear():
    case = _case()
    frozen = deepcopy(case)
    result = run_risk_policy_parity(case)
    assert result["status"] == "parity"
    assert result["same_input"] is True
    assert result["outputs"]["v1"]["approved_for_entry"] is True
    assert result["outputs"]["v2"]["approved_for_entry"] is True
    assert result["diagnostics"]["v1_position_budget"]["target_quantity"] == 100
    assert result["diagnostics"]["v2_risk_policy"]["approved_for_entry"] is True
    assert case == frozen
    assert result["acceptance_scope"] == "entry_approval_only"
    assert result["position_sizing_semantics_claimed_equivalent"] is False


def test_real_v1_v2_risk_adapters_report_position_sizing_boundary_divergence():
    case = _case()
    case["v1"]["current_quantity"] = 200
    case["v1"]["requested_target_quantity"] = 300
    case["v1"]["market_value"] = 20000.0
    case["v2"]["state"]["single_bond_position_pct"] = 20.0
    result = run_risk_policy_parity(case)
    assert result["status"] == "diverged"
    assert result["outputs"]["v1"]["approved_for_entry"] is False
    assert result["outputs"]["v2"]["approved_for_entry"] is True
    assert result["diagnostics"]["v1_position_budget"]["target_quantity"] == 200
