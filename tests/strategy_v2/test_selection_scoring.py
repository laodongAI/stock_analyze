from backend.strategy_v2.application.selection_scoring import _percentile_ranks, rank_candidates
from stock_analysis.strategy_set_presets import PRESETS
from backend.strategy_v2.application.v1_native_migration import build_contract


def test_selection_scoring_returns_exactly_ten_with_full_evidence():
    preset = next(item for item in PRESETS if item.strategy_id == "rs_node_kdj")
    contract = build_contract(preset, "selection")
    factors = [item["factor"] for item in contract["score_factors"]]
    rows = [
        {
            "symbol": f"123{i:03d}",
            "amount": 30_000_000 + i,
            "history_days": 10,
            "factor_values": {factor: float((i * 7 + j * 11) % 101) for j, factor in enumerate(factors)},
        }
        for i in range(12)
    ]
    rows.append({
        "symbol": "bad001", "amount": 1, "history_days": 1,
        "factor_values": {factor: 50.0 for factor in factors},
    })
    result = rank_candidates(contract, rows, snapshot_id="snapshot-1").as_dict()
    assert result["status"] == "ready"
    assert result["selected_count"] == 10
    assert len(result["candidates"]) == 12
    assert result["excluded"][0]["symbol"] == "bad001"
    assert all(item["snapshot_id"] == "snapshot-1" for item in result["selected"])
    assert result["selected"] == sorted(
        result["selected"], key=lambda item: (-item["score"], -item["amount"], item["symbol"])
    )


def test_selection_scoring_never_publishes_partial_top_ten():
    preset = PRESETS[0]
    contract = build_contract(preset, "selection")
    factors = [item["factor"] for item in contract["score_factors"]]
    rows = [{
        "symbol": f"123{i:03d}", "amount": 30_000_000, "history_days": 10,
        "factor_scores": {factor: 50.0 for factor in factors},
    } for i in range(9)]
    result = rank_candidates(contract, rows, snapshot_id="snapshot-2").as_dict()
    assert result["status"] == "insufficient_candidates"
    assert result["selected_count"] == 0
    assert result["blockers"] == ["eligible_candidates_below_minimum:9/10"]


def test_percentile_rank_matches_average_ties_and_missing_zero():
    ranks = _percentile_ranks({"a": 10.0, "b": 10.0, "c": 20.0, "missing": None})
    assert ranks == {"a": 0.5, "b": 0.5, "c": 1.0, "missing": 0.0}

def test_selection_scoring_allows_three_to_nine_without_weakening_filters():
    preset = PRESETS[0]
    contract = build_contract(preset, "selection")
    contract["min_count"] = 3
    contract["max_count"] = 10
    factors = [item["factor"] for item in contract["score_factors"]]
    rows = [{
        "symbol": f"123{i:03d}", "amount": 30_000_000, "history_days": 10,
        "factor_values": {factor: float(i + j) for j, factor in enumerate(factors)},
    } for i in range(5)]
    result = rank_candidates(contract, rows, snapshot_id="snapshot-partial").as_dict()
    assert result["status"] == "ready"
    assert result["execution_ready"] is True
    assert result["selected_count"] == 5
    assert result["selection_mode"] == "partial_cash_reserve"
    assert result["cash_reserve_ratio"] == 0.5
    assert result["blockers"] == []


def test_selection_scoring_blocks_below_minimum_and_keeps_research_candidates():
    preset = PRESETS[0]
    contract = build_contract(preset, "selection")
    contract["min_count"] = 3
    factors = [item["factor"] for item in contract["score_factors"]]
    rows = [{
        "symbol": f"123{i:03d}", "amount": 30_000_000, "history_days": 10,
        "factor_values": {factor: float(i + j) for j, factor in enumerate(factors)},
    } for i in range(2)]
    result = rank_candidates(contract, rows, snapshot_id="snapshot-too-small").as_dict()
    assert result["status"] == "insufficient_candidates"
    assert result["execution_ready"] is False
    assert result["selected_count"] == 0
    assert result["candidate_count"] == 2
    assert result["blockers"] == ["eligible_candidates_below_minimum:2/3"]


def test_selection_scoring_rejects_invalid_min_max_range():
    preset = PRESETS[0]
    contract = build_contract(preset, "selection")
    contract["min_count"] = 11
    contract["max_count"] = 10
    try:
        rank_candidates(contract, [], snapshot_id="snapshot-invalid-range")
    except ValueError as exc:
        assert "min_count" in str(exc)
    else:
        raise AssertionError("invalid selection range must fail closed")
