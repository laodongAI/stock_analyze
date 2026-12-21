import pytest

from backend.strategy_v2.application.selection_hard_filters import evaluate_hard_filters, HardFilterConfig
from backend.strategy_v2.application.selection_scoring import _percentile_ranks, rank_candidates
from stock_analysis.strategy_set_presets import PRESETS
from backend.strategy_v2.application.v1_native_migration import build_contract


def safe_candidate():
    return {"is_redeem_announced": False, "redeem_days_remaining": 30,
            "avg_amount_5d": 50_000_000, "remaining_size": 500_000_000,
            "price": 120.0, "premium_pct": 15.0, "is_stock_st": False,
            "credit_rating": "AA", "delisting_risk": False, "is_suspended": False,
            "months_to_maturity": 24, "failed_repricing_consecutive_limit_down": 0}


def test_hard_filters_fail_closed_on_missing_or_malformed_evidence():
    row = safe_candidate()
    del row["credit_rating"]
    assert evaluate_hard_filters(row)["new_entry_allowed"] is False
    row = safe_candidate()
    row["is_stock_st"] = "false"
    assert evaluate_hard_filters(row)["new_entry_allowed"] is False


@pytest.mark.parametrize(("field", "value", "reason"), [
    ("is_redeem_announced", True, "HARD_FILTER_REDEEM_ANNOUNCED"),
    ("redeem_days_remaining", 5, "HARD_FILTER_REDEEM_IMMINENT"),
    ("avg_amount_5d", 10_000_000, "HARD_FILTER_LIQUIDITY"),
    ("remaining_size", 100_000_000, "HARD_FILTER_REMAINING_SIZE"),
    ("price", 160.0, "HARD_FILTER_HIGH_PRICE_HIGH_PREMIUM"),
    ("is_stock_st", True, "HARD_FILTER_ST_STOCK"),
    ("credit_rating", "A+", "HARD_FILTER_CREDIT_RATING"),
    ("delisting_risk", True, "HARD_FILTER_DELISTING_RISK"),
    ("is_suspended", True, "HARD_FILTER_SUSPENDED"),
    ("months_to_maturity", 2, "HARD_FILTER_NEAR_MATURITY"),
    ("failed_repricing_consecutive_limit_down", 2, "HARD_FILTER_FAILED_REPRICING_LIMIT_DOWN"),
])
def test_each_hard_filter_red_line(field, value, reason):
    row = safe_candidate()
    row[field] = value
    if field == "price":
        row["premium_pct"] = 40
    result = evaluate_hard_filters(row)
    assert result["new_entry_allowed"] is False
    assert reason in result["reasons"]


def test_strategy_profile_can_version_liquidity_threshold():
    row = safe_candidate()
    row["avg_amount_5d"] = 20_000_000
    result = evaluate_hard_filters(row, HardFilterConfig(
        config_version="cb-bond-defensive-v1", profile="bond_defensive",
        min_avg_amount_5d=15_000_000))
    assert result["passed"] is True


def test_price_premium_watch_band_blocks_new_entry():
    row = safe_candidate()
    row["price"], row["premium_pct"] = 140, 30
    result = evaluate_hard_filters(row)
    assert "HARD_FILTER_PRICE_PREMIUM_WATCH" in result["reasons"]
    assert "PRICE_PREMIUM_WATCH_NO_NEW_ENTRY" in result["warnings"]


def test_selection_scoring_range_and_cash_reserve():
    preset = next(item for item in PRESETS if item.strategy_id == "rs_node_kdj")
    contract = build_contract(preset, "selection")
    contract.update(min_count=4, max_count=10)
    factors = [item["factor"] for item in contract["score_factors"]]
    rows = [{"symbol": f"123{i:03d}", "amount": 30_000_000, "history_days": 10,
             "factor_values": {factor: float(i + j) for j, factor in enumerate(factors)}}
            for i in range(6)]
    result = rank_candidates(contract, rows, snapshot_id="partial").as_dict()
    assert result["execution_ready"] is True
    assert result["selected_count"] == 6
    assert result["cash_reserve_ratio"] == 0.4
    assert result["selection_mode"] == "partial_cash_reserve"


def test_selection_scoring_blocks_below_minimum_and_keeps_candidates():
    preset = next(item for item in PRESETS if item.strategy_id == "rs_node_kdj")
    contract = build_contract(preset, "selection")
    contract.update(min_count=4, max_count=10)
    result = rank_candidates(contract, [], snapshot_id="few").as_dict()
    assert result["execution_ready"] is False
    assert result["selected_count"] == 0
    assert result["blockers"] == ["eligible_candidates_below_minimum:0/4"]


def test_legacy_selection_contract_retains_exact_target_semantics():
    preset = next(item for item in PRESETS if item.strategy_id == "rs_node_kdj")
    contract = build_contract(preset, "selection")
    assert "min_count" not in contract
    assert contract["target_count"] == 10


def test_required_factor_evidence_excludes_missing_reversal_candidate_instead_of_scoring_zero():
    contract = {
        "target_count": 1, "min_count": 1, "max_count": 1,
        "filters": {"min_amount": 1, "min_hist_days": 1},
        "score_factors": [
            {"factor": "early_momentum_5m", "weight": 1.0},
            {"factor": "same_slot_volume_5m", "weight": 1.0},
        ],
        "required_factor_evidence": ["early_momentum_5m", "same_slot_volume_5m"],
    }
    rows = [
        {"symbol": "123001", "amount": 100, "history_days": 10,
         "factor_values": {"early_momentum_5m": 0.8, "same_slot_volume_5m": 1.5}},
        {"symbol": "123002", "amount": 1000, "history_days": 10,
         "factor_values": {"early_momentum_5m": 0.9, "same_slot_volume_5m": None}},
    ]
    result = rank_candidates(contract, rows, snapshot_id="reversal")
    assert [item["symbol"] for item in result.selected] == ["123001"]
    assert result.excluded[0]["symbol"] == "123002"
    assert "factor_evidence_missing:same_slot_volume_5m" in result.excluded[0]["reasons"]


def test_percentile_rank_matches_average_ties_and_missing_zero():
    assert _percentile_ranks({"a": 10.0, "b": 10.0, "c": 20.0, "missing": None}) == {
        "a": 0.5, "b": 0.5, "c": 1.0, "missing": 0.0}



def test_selection_scoring_applies_configured_price_premium_and_stock_linkage_filters():
    contract = {
        "target_count": 1,
        "min_count": 1,
        "max_count": 1,
        "filters": {
            "min_amount": 10_000_000,
            "min_hist_days": 3,
            "min_price": 90,
            "max_price": 150,
            "max_premium": 30,
            "require_stock_linkage": True,
        },
        "score_factors": [{"factor": "momentum", "weight": 1.0}],
    }
    base = {
        "symbol": "123001", "amount": 30_000_000, "history_days": 10,
        "price": 120, "premium_pct": 20, "stock_code": "600000",
        "factor_values": {"momentum": 0.8},
    }
    accepted = rank_candidates(contract, [base], snapshot_id="filters-ok")
    assert accepted.selected[0]["symbol"] == "123001"

    too_expensive = {**base, "price": 160}
    result = rank_candidates(contract, [too_expensive], snapshot_id="price-high")
    assert result.selected == ()
    assert "price_above_maximum" in result.excluded[0]["reasons"]

    too_premium = {**base, "premium_pct": 35}
    result = rank_candidates(contract, [too_premium], snapshot_id="premium-high")
    assert result.selected == ()
    assert "premium_above_maximum" in result.excluded[0]["reasons"]

    no_stock = {**base, "stock_code": ""}
    result = rank_candidates(contract, [no_stock], snapshot_id="stock-link-missing")
    assert result.selected == ()
    assert "stock_linkage_missing" in result.excluded[0]["reasons"]
