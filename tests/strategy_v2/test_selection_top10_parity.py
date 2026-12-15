from __future__ import annotations

from backend.strategy_v2.application.selection_top10_parity import (
    run_selection_top10_parity,
)


def _case(*, reverse_v2: bool = False):
    candidates = []
    for index in range(1, 13):
        code = f"{index:06d}"
        candidates.append({
            "v1_item": {
                "code": code, "name": code, "amount": float(index),
                "price": 100.0, "premium": 10.0,
                "stock_linkage": "bond_stock_both_up", "profile_known": True,
                "score_parts": {"liquidity": float(index)},
                "reasons": [],
            },
            "v2_candidate": {
                "symbol": code, "amount": float(index), "history_days": 200,
                "factor_values": {
                    "amount": float(13 - index if reverse_v2 else index),
                },
            },
            "daily_bars": [],
        })
    return {
        "snapshot_id": "frozen-selection-2026-12-15T09:45:00+08:00",
        "v1": {
            "filters": {
                "min_amount": 2, "min_price": 80, "max_price": 180,
                "max_premium": 40, "min_history_days": 0,
                "require_stock_linkage": False,
            },
            "enabled_rules": {},
            "weights": {"amount": 1.0},
        },
        "v2": {
            "contract": {
                "target_count": 10,
                "filters": {"min_amount": 2, "min_hist_days": 0},
                "score_factors": [{"factor": "amount", "weight": 1.0}],
            },
        },
        "candidates": candidates,
    }


def test_real_v1_v2_selection_adapters_match_top10_order_and_hard_exclusions():
    result = run_selection_top10_parity(_case())
    assert result["status"] == "parity"
    assert result["same_input"] is True
    assert result["input_sha256"]
    assert result["outputs"]["v1"]["selected_symbols"] == [
        f"{index:06d}" for index in range(12, 2, -1)
    ]
    assert result["outputs"]["v1"]["hard_excluded_symbols"] == ["000001"]
    assert result["acceptance_scope"] == "top10_order_and_hard_exclusion_identity_only"
    assert result["score_values_are_not_claimed_equivalent"] is True


def test_real_v1_v2_selection_adapter_reports_top10_divergence():
    result = run_selection_top10_parity(_case(reverse_v2=True))
    assert result["status"] == "diverged"
    assert result["difference_count"] > 0
    assert result["outputs"]["v1"]["selected_symbols"] != result["outputs"]["v2"]["selected_symbols"]
    assert result["score_values_are_not_claimed_equivalent"] is True
