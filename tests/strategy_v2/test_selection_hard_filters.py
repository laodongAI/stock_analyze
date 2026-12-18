import pytest

from backend.strategy_v2.application.selection_hard_filters import (
    HardFilterConfig,
    evaluate_hard_filters,
)


def safe_candidate():
    return {
        "is_redeem_announced": False,
        "redeem_days_remaining": 30,
        "avg_amount_5d": 50_000_000,
        "remaining_size": 500_000_000,
        "price": 120.0,
        "premium_pct": 15.0,
        "is_stock_st": False,
        "credit_rating": "AA",
        "delisting_risk": False,
        "is_suspended": False,
        "months_to_maturity": 24,
        "failed_repricing_consecutive_limit_down": 0,
    }


def test_hard_filters_accept_safe_candidate_with_versioned_evidence():
    result = evaluate_hard_filters(safe_candidate())
    assert result["passed"] is True
    assert result["new_entry_allowed"] is True
    assert result["config_version"] == "cb-hard-filters-v1"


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
def test_hard_filters_block_each_red_line(field, value, reason):
    row = safe_candidate()
    row[field] = value
    if field == "price":
        row["premium_pct"] = 40.0
    result = evaluate_hard_filters(row)
    assert result["passed"] is False
    assert result["new_entry_allowed"] is False
    assert reason in result["reasons"]


def test_missing_or_invalid_evidence_fails_closed():
    row = safe_candidate()
    del row["credit_rating"]
    result = evaluate_hard_filters(row)
    assert result["passed"] is False
    assert "EVIDENCE_MISSING:credit_rating" in result["reasons"]

    row = safe_candidate()
    row["is_stock_st"] = "false"
    result = evaluate_hard_filters(row)
    assert result["passed"] is False


def test_balanced_profile_can_override_liquidity_threshold_immutably():
    row = safe_candidate()
    row["avg_amount_5d"] = 20_000_000
    result = evaluate_hard_filters(row, HardFilterConfig(
        config_version="cb-hard-filters-bond-v1",
        profile="bond_defensive",
        min_avg_amount_5d=15_000_000,
    ))
    assert result["passed"] is True


def test_watch_band_is_visible_and_blocks_new_entry():
    row = safe_candidate()
    row["price"] = 140
    row["premium_pct"] = 30
    result = evaluate_hard_filters(row)
    assert result["passed"] is False
    assert "PRICE_PREMIUM_WATCH_NO_NEW_ENTRY" in result["warnings"]
    assert "HARD_FILTER_PRICE_PREMIUM_WATCH" in result["reasons"]
