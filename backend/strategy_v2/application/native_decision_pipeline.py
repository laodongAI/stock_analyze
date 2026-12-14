"""Orchestrate native selection, risk, entry and exit evaluators for one decision."""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from .entry_exit_evaluators import evaluate_entry_state, evaluate_exit_state
from .risk_policy import evaluate_risk_policy
from .selection_scoring import rank_candidates


def evaluate_native_strategy_decision(
    contracts: Mapping[str, Mapping[str, Any]],
    candidates: Sequence[Mapping[str, Any]],
    *,
    symbol: str,
    snapshot_id: str,
    features: Mapping[str, Any],
    state: Mapping[str, Any],
    risk_state: Mapping[str, Any],
) -> dict[str, Any]:
    """Shared pure decision pipeline; does not submit orders or mutate a ledger."""
    required = {"selection", "buy", "sell", "risk"}
    if set(contracts) != required:
        return {"action": "BLOCKED", "reason_code": "STRATEGY_CONTRACTS_INCOMPLETE"}
    if not symbol or not snapshot_id:
        return {"action": "BLOCKED", "reason_code": "DECISION_IDENTITY_MISSING"}

    has_position = state.get("has_position") is True
    if has_position:
        risk = evaluate_risk_policy(contracts["risk"], risk_state, has_position=True).as_dict()
        if risk["force_exit"]:
            return {
                "action": "EXIT", "reason_code": "RISK_POLICY_EMERGENCY_EXIT",
                "selection": None, "risk": risk, "exit": None, "entry": None,
            }
        exit_result = evaluate_exit_state(contracts["sell"], features, state)
        if exit_result["action"] in {"EXIT", "REDUCE"}:
            return {
                "action": exit_result["action"], "reason_code": exit_result["reason_code"],
                "selection": None, "risk": risk, "exit": exit_result, "entry": None,
            }
        return {
            "action": "HOLD" if exit_result["action"] == "HOLD" else "BLOCKED",
            "reason_code": exit_result.get("reason_code", "EXIT_EVALUATION_BLOCKED"),
            "selection": None, "risk": risk, "exit": exit_result, "entry": None,
            "risk_warnings": risk["blockers"],
        }

    selection = rank_candidates(contracts["selection"], candidates, snapshot_id=snapshot_id).as_dict()
    risk = evaluate_risk_policy(contracts["risk"], risk_state, has_position=False).as_dict()
    if selection["status"] != "ready":
        return {
            "action": "BLOCKED", "reason_code": "SELECTION_POOL_NOT_READY",
            "selection": selection, "risk": risk, "exit": None, "entry": None,
        }
    selected = {item["symbol"] for item in selection["selected"]}
    if symbol not in selected:
        return {
            "action": "HOLD", "reason_code": "SYMBOL_NOT_IN_TOP_10",
            "selection": selection, "risk": risk, "exit": None, "entry": None,
        }
    if not risk["approved_for_entry"]:
        return {
            "action": "BLOCKED", "reason_code": "RISK_POLICY_BLOCKED",
            "selection": selection, "risk": risk, "exit": None, "entry": None,
        }
    entry = evaluate_entry_state(contracts["buy"], features, state)
    return {
        "action": entry["action"],
        "reason_code": entry.get("reason_code", "ENTRY_EVALUATION_UNKNOWN"),
        "selection": selection, "risk": risk, "exit": None, "entry": entry,
    }
