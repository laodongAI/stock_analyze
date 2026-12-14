from __future__ import annotations

import pandas as pd

from domains.selection.candidate_rules import evaluate_selection_candidate


def _candidate(**overrides):
    item = {
        "code": "123001", "name": "甲转债", "amount": 100000,
        "price": 120, "premium": 10, "stock_linkage": "normal",
        "profile_known": True, "higher_high_higher_low_15m": True,
        "second_bottom_confirmed_15m": True,
        "score_parts": {"liquidity": 15},
        "reasons": [],
    }
    item.update(overrides)
    return item


def _daily():
    return pd.DataFrame({
        "close": [100, 101, 103],
        "volume": [100, 100, 130],
    })


def test_selection_candidate_domain_derives_prior_two_day_structure_and_score():
    original = _candidate()
    accepted, result = evaluate_selection_candidate(
        original, {}, {}, {"prior_2day": 1}, _daily(),
    )
    assert accepted is True
    assert result["score_parts"]["prior_2day_price_volume"] == 10
    assert result["score_parts"]["higher_high_higher_low"] == 10
    assert result["score_parts"]["second_bottom_15m"] == 10
    assert result["score"] == 100
    assert "prior_2day_price_volume" not in original["score_parts"]


def test_selection_candidate_domain_applies_hard_filter_reasons():
    accepted, result = evaluate_selection_candidate(
        _candidate(amount=1), {"min_amount": 100}, {}, {}, None,
    )
    assert accepted is False
    assert "成交额低于策略下限" in result["reasons"]

    accepted, result = evaluate_selection_candidate(
        _candidate(profile_known=False), {}, {}, {}, None,
    )
    assert accepted is False
    assert "债券档案缺失，暂不纳入自动监控" in result["reasons"]


def test_selection_candidate_domain_requires_history_and_respects_market_block():
    accepted, result = evaluate_selection_candidate(
        _candidate(), {"min_history_days": 5},
        {"prior_2day_price_volume": True}, {}, _daily(),
    )
    assert accepted is False
    assert "日线历史不足5个交易日" in result["reasons"]

    accepted, result = evaluate_selection_candidate(
        _candidate(), {}, {}, {}, None, "当前市场状态不允许选债",
    )
    assert accepted is False
    assert "当前市场状态不允许选债" in result["reasons"]
