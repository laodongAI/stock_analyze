"""Real V1/V2 risk-decision comparison over one frozen account state."""
from __future__ import annotations

from typing import Any, Mapping

from backend.strategy_v2.application.risk_policy import evaluate_risk_policy
from backend.strategy_v2.application.strategy_domain_parity import compare_strategy_domain
from stock_analysis.paper_execution import calculate_risk_limited_target_quantity


def _v1_risk(payload: Mapping[str, Any]) -> dict[str, Any]:
    result = calculate_risk_limited_target_quantity(**dict(payload["v1"]))
    return {"approved_for_entry": bool(result.get("allowed"))}


def _v2_risk(payload: Mapping[str, Any]) -> dict[str, Any]:
    result = evaluate_risk_policy(
        payload["v2"]["contract"], payload["v2"]["state"],
        has_position=bool(payload["v2"].get("has_position")),
    )
    return {
        "approved_for_entry": bool(result.approved_for_entry),
        "force_exit": bool(result.force_exit),
    }


def run_risk_policy_parity(case: Mapping[str, Any]) -> dict[str, Any]:
    """Compare the production V1 position-budget rule with native V2 risk policy.

    The equality scope is entry approval only. V1 sizing outputs and V2 emergency
    exit semantics are retained as diagnostics, not silently treated as equivalent.
    """
    if not isinstance(case, Mapping) or not isinstance(case.get("v1"), Mapping) or not isinstance(case.get("v2"), Mapping):
        raise ValueError("risk parity requires frozen V1 and V2 inputs")
    result = compare_strategy_domain(
        "risk", inputs=dict(case), v1_runner=_v1_risk, v2_runner=_v2_risk,
    )
    v1_detail = calculate_risk_limited_target_quantity(**dict(case["v1"]))
    v2_detail = evaluate_risk_policy(
        case["v2"]["contract"], case["v2"]["state"],
        has_position=bool(case["v2"].get("has_position")),
    ).as_dict()
    result["diagnostics"] = {
        "v1_position_budget": v1_detail,
        "v2_risk_policy": v2_detail,
    }
    result["acceptance_scope"] = "entry_approval_only"
    result["position_sizing_semantics_claimed_equivalent"] = False
    return result


__all__ = ["run_risk_policy_parity"]
