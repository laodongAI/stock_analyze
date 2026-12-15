"""Real V1/V2 Top-10 selection adapter over one frozen candidate snapshot.

The V1 side calls the production candidate eligibility and weighted-score rules.
The V2 side calls the native percentile-rank selection engine. This adapter compares
selected order and hard-exclusion identities without hiding score-semantic differences.
"""
from __future__ import annotations

from typing import Any, Mapping

import pandas as pd

from backend.strategy_v2.application.selection_scoring import rank_candidates
from backend.strategy_v2.application.strategy_domain_parity import compare_strategy_domain
from domains.selection.candidate_rules import evaluate_selection_candidate


def _v1_top10(payload: Mapping[str, Any]) -> dict[str, Any]:
    filters = payload["v1"]["filters"]
    enabled_rules = payload["v1"].get("enabled_rules") or {}
    weights = payload["v1"]["weights"]
    accepted, excluded = [], []
    for row in payload["candidates"]:
        v1_item = row["v1_item"]
        daily_rows = row.get("daily_bars") or []
        daily = pd.DataFrame(daily_rows) if daily_rows else None
        ok, evaluated = evaluate_selection_candidate(
            v1_item, filters, enabled_rules, weights, daily,
            payload["v1"].get("market_block_reason"),
        )
        if ok:
            accepted.append(evaluated)
        else:
            excluded.append(str(evaluated.get("code") or ""))
    # Match V1 run_combination_selection ordering exactly: score then amount,
    # both descending; Python's stable sort retains input order for exact ties.
    accepted.sort(
        key=lambda item: (
            float(item.get("score") or 0.0),
            float(item.get("amount") or 0.0),
        ),
        reverse=True,
    )
    selected = accepted[:10]
    return {
        "selected_symbols": [str(item.get("code") or "") for item in selected],
        "hard_excluded_symbols": sorted(excluded),
        "eligible_count": len(accepted),
        "selected_count": len(selected),
        "state": "ready" if len(selected) == 10 else "insufficient_candidates",
        "v1_scores": {
            str(item.get("code") or ""): float(item.get("score") or 0.0)
            for item in accepted
        },
    }


def _v2_top10(payload: Mapping[str, Any]) -> dict[str, Any]:
    candidates = [
        {
            "symbol": str(row["v2_candidate"]["symbol"]),
            "amount": row["v2_candidate"].get("amount"),
            "history_days": row["v2_candidate"].get("history_days"),
            "factor_values": row["v2_candidate"].get("factor_values") or {},
        }
        for row in payload["candidates"]
    ]
    result = rank_candidates(
        payload["v2"]["contract"], candidates,
        snapshot_id=str(payload["snapshot_id"]),
    ).as_dict()
    return {
        "selected_symbols": [str(item["symbol"]) for item in result["selected"]],
        "hard_excluded_symbols": sorted(
            str(item["symbol"]) for item in result["excluded"]
        ),
        "eligible_count": len(result["candidates"]),
        "selected_count": len(result["selected"]),
        "state": result["status"],
        "v2_scores": {
            str(item["symbol"]): float(item["score"])
            for item in result["candidates"]
        },
        "blockers": result["blockers"],
    }


def run_selection_top10_parity(case: Mapping[str, Any]) -> dict[str, Any]:
    """Compare production V1 and V2 selection functions using identical frozen data."""
    if not isinstance(case, Mapping):
        raise TypeError("selection parity case must be a mapping")
    if not case.get("snapshot_id"):
        raise ValueError("snapshot_id is required for reproducible selection parity")
    if not isinstance(case.get("candidates"), list):
        raise ValueError("candidates must be a frozen list")
    if not isinstance(case.get("v1"), Mapping) or not isinstance(case.get("v2"), Mapping):
        raise ValueError("both V1 and V2 strategy configurations are required")
    result = compare_strategy_domain(
        "selection", inputs=dict(case),
        v1_runner=_v1_top10, v2_runner=_v2_top10,
    )
    if result.get("status") == "parity":
        result["acceptance_scope"] = "top10_order_and_hard_exclusion_identity_only"
        result["score_values_are_not_claimed_equivalent"] = True
    else:
        result["acceptance_scope"] = "top10_order_and_hard_exclusion_identity_only"
        result["score_values_are_not_claimed_equivalent"] = True
    return result


__all__ = ["run_selection_top10_parity"]
