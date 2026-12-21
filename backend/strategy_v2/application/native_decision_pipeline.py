"""Orchestrate native selection, risk, entry and exit evaluators for one decision."""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from .entry_exit_evaluators import evaluate_entry_state, evaluate_exit_state
from .risk_policy import evaluate_risk_policy
from .selection_scoring import rank_candidates
from .multi_timeframe_reversal import (
    evaluate_reversal_entry, evaluate_reversal_exit, reversal_selection_factors,
)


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
        if isinstance(contracts["sell"].get("multi_timeframe_reversal"), Mapping):
            exit_result = evaluate_reversal_exit(
                contracts["sell"]["multi_timeframe_reversal"], features, state, risk_state,
            )
        else:
            exit_result = evaluate_exit_state(contracts["sell"], features, state)
        if exit_result["action"] in {"EXIT", "REDUCE"}:
            return {
                "action": exit_result["action"], "reason_code": exit_result["reason_code"],
                "selection": None, "risk": risk, "exit": exit_result, "entry": None,
            }
        if (
            exit_result["action"] == "HOLD"
            and isinstance(contracts["buy"].get("multi_timeframe_reversal"), Mapping)
        ):
            selection_candidates = []
            for candidate in candidates:
                row = dict(candidate)
                reversal_features = row.get("reversal_features")
                if isinstance(reversal_features, Mapping):
                    factor_values = dict(row.get("factor_values") or {})
                    factor_values.update(reversal_selection_factors(reversal_features))
                    row["factor_values"] = factor_values
                selection_candidates.append(row)
            selection = rank_candidates(
                contracts["selection"], selection_candidates, snapshot_id=snapshot_id,
            ).as_dict()
            selected = {item["symbol"] for item in selection["selected"]}
            if (
                selection["status"] == "ready" and symbol in selected
                and risk["approved_for_entry"]
            ):
                entry = evaluate_reversal_entry(
                    contracts["buy"]["multi_timeframe_reversal"], features, state,
                )
                if entry["action"] == "BUY":
                    return {
                        "action": "BUY", "reason_code": entry["reason_code"],
                        "selection": selection, "risk": risk,
                        "exit": exit_result, "entry": entry,
                    }
                return {
                    "action": "HOLD" if entry["action"] == "HOLD" else "BLOCKED",
                    "reason_code": entry.get("reason_code", "REVERSAL_ADDON_NOT_READY"),
                    "selection": selection, "risk": risk,
                    "exit": exit_result, "entry": entry,
                }
        return {
            "action": "HOLD" if exit_result["action"] == "HOLD" else "BLOCKED",
            "reason_code": exit_result.get("reason_code", "EXIT_EVALUATION_BLOCKED"),
            "selection": None, "risk": risk, "exit": exit_result, "entry": None,
            "risk_warnings": risk["blockers"],
        }

    selection_candidates = []
    for candidate in candidates:
        row = dict(candidate)
        reversal_features = row.get("reversal_features")
        if isinstance(reversal_features, Mapping):
            factor_values = dict(row.get("factor_values") or {})
            factor_values.update(reversal_selection_factors(reversal_features))
            row["factor_values"] = factor_values
        selection_candidates.append(row)
    selection = rank_candidates(
        contracts["selection"], selection_candidates, snapshot_id=snapshot_id,
    ).as_dict()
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
    if isinstance(contracts["buy"].get("multi_timeframe_reversal"), Mapping):
        entry = evaluate_reversal_entry(
            contracts["buy"]["multi_timeframe_reversal"], features, state,
        )
    else:
        entry = evaluate_entry_state(contracts["buy"], features, state)
    return {
        "action": entry["action"],
        "reason_code": entry.get("reason_code", "ENTRY_EVALUATION_UNKNOWN"),
        "selection": selection, "risk": risk, "exit": None, "entry": entry,
    }


def evaluate_native_strategy_decision_from_market_data(
    contracts: Mapping[str, Mapping[str, Any]],
    candidates: Sequence[Mapping[str, Any]],
    *,
    symbol: str,
    snapshot_id: str,
    state: Mapping[str, Any],
    risk_state: Mapping[str, Any],
    market_data: Mapping[str, Any],
    aliases: Sequence[Any],
    feature_policy: Any = None,
) -> dict[str, Any]:
    """Build point-in-time multi-asset features then run the pure native pipeline.

    This is a research/decision integration boundary only: it does not fetch
    market data, approve strategies, submit orders, or mutate paper/backtest ledgers.
    Any unsupported or missing feature alias is rejected by the snapshot assembler
    or the downstream evaluator's fail-closed feature checks.
    """
    from .native_snapshot_provider import build_native_multi_asset_decision_snapshot

    if not isinstance(market_data, Mapping):
        return {"action": "BLOCKED", "reason_code": "MARKET_DATA_INPUT_INVALID"}
    try:
        features = build_native_multi_asset_decision_snapshot(
            **dict(market_data), aliases=aliases, policy=feature_policy,
        )
    except (TypeError, ValueError) as exc:
        return {
            "action": "BLOCKED", "reason_code": "NATIVE_FEATURE_SNAPSHOT_BLOCKED",
            "reason": str(exc), "selection": None, "risk": None,
            "exit": None, "entry": None,
        }
    result = evaluate_native_strategy_decision(
        contracts, candidates, symbol=symbol, snapshot_id=snapshot_id,
        features=features, state=state, risk_state=risk_state,
    )
    result["feature_snapshot"] = features.get("__meta__")
    return result
