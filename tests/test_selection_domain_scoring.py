from __future__ import annotations

from domains.selection.scoring import weighted_score


def _max_parts():
    return {
        "liquidity": 15,
        "stock_strength": 12,
        "stock_linkage_15m": 5,
        "opening_15m_strength": 10,
        "kdj_15m": 12,
        "second_bottom_15m": 10,
        "bond_momentum": 8,
        "rebound": 10,
        "macd_acceleration_15m": 10,
        "macd_5m": 6,
        "volume": 10,
        "prior_2day_price_volume": 10,
        "higher_high_higher_low": 10,
    }


def test_selection_domain_default_factor_mix_scores_complete_candidate_at_100():
    item = {"score_parts": _max_parts()}
    assert weighted_score(item, {}) == 100.0
    assert item["score_parts"] == _max_parts()


def test_selection_domain_applies_factor_switches_before_weighting():
    item = {"score_parts": _max_parts()}
    score = weighted_score(
        item,
        {"relative_strength": 1},
        {
            "opening_15m_strength": False,
            "stock_bond_relative_strength": False,
        },
    )
    assert score == 0.0


def test_selection_domain_clamps_invalid_weights_and_uses_fallback_mix():
    item = {"score_parts": _max_parts()}
    assert weighted_score(
        item, {"amount": 2, "relative_strength": -1},
    ) == 100.0
    assert weighted_score(
        item, {"amount": "not-a-number", "volume": None},
    ) == 100.0
