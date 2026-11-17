# -*- coding: utf-8 -*-
"""波动规律引擎测试：使用纯合成特征，不触网、不依赖真实行情。"""
import pytest

from stock_analysis.behavior import (
    BUILTIN_RULES,
    RuleCondition,
    RuleEvidence,
    RuleSpec,
    StrategyPolicy,
    adapt_strategy,
    match_rule,
    match_rules,
)


def test_builtin_rules_are_research_only_until_evidence_review():
    assert BUILTIN_RULES
    assert all(rule.status == "research" for rule in BUILTIN_RULES)
    assert all(not rule.parameter_overrides for rule in BUILTIN_RULES)


def test_missing_features_are_not_treated_as_neutral_or_passed():
    rule = BUILTIN_RULES[0]
    result = match_rule(rule, {"opening_gap_pct": 0.02})
    assert result.feature_coverage == 0.5
    assert result.live_triggered is False
    assert result.missing_features == ("return_first_15m",)
    assert result.historical_fit == "insufficient"


def test_live_trigger_and_historical_fit_are_independent():
    rule = BUILTIN_RULES[0]
    result = match_rule(
        rule,
        {"opening_gap_pct": 0.02, "return_first_15m": -0.01},
        RuleEvidence(sample_count=80, match_rate=0.74, expectancy=0.001),
    )
    assert result.live_triggered is True
    assert result.historical_fit == "strong"
    assert result.live_score == 1.0


def test_failed_condition_prevents_live_trigger():
    rule = BUILTIN_RULES[0]
    result = match_rule(
        rule,
        {"opening_gap_pct": 0.02, "return_first_15m": 0.002},
    )
    assert result.live_triggered is False
    assert result.failed_conditions == ("开盘15分钟回落至少0.3%",)


def test_match_rules_orders_currently_triggered_rules_first():
    results = match_rules(
        BUILTIN_RULES[:2],
        {
            "opening_gap_pct": 0.02,
            "return_first_15m": -0.01,
            "first_15m_return": -0.01,
            "reclaimed_open": True,
            "made_morning_high": True,
            "pullback_holds_swing_low": True,
        },
    )
    assert all(item.live_triggered for item in results)


def _validated_rule(rule_id, priority, overrides):
    return RuleSpec(
        rule_id=rule_id,
        name=rule_id,
        category="trend",
        description="测试用已验证规律",
        conditions=(RuleCondition("trend_ok", "truthy"),),
        status="validated",
        min_samples=30,
        strategy_key="swing_low",
        priority=priority,
        parameter_overrides=overrides,
    )


def test_strategy_adaptation_only_uses_validated_triggered_rules_and_bounds():
    rule = _validated_rule("test.safe", 90, {"volume_mult": 1.5})
    match = match_rule(rule, {"trend_ok": True}, RuleEvidence(100, 0.8))
    policy = StrategyPolicy("swing_low", {"volume_mult": (0.8, 2.0)})
    result = adapt_strategy(
        [match],
        {"swing_low": {"volume_mult": 1.0}},
        {"swing_low": policy},
    )
    assert result["recommendations"]["swing_low"]["volume_mult"] == 1.5
    assert result["auto_parameter_changes"] is True
    assert result["requires_backtest"] is True
    assert result["execution_allowed"] is False


def test_research_rule_cannot_change_strategy_parameters():
    rule = BUILTIN_RULES[0]
    match = match_rule(
        rule,
        {"opening_gap_pct": 0.02, "return_first_15m": -0.01},
        RuleEvidence(100, 0.8),
    )
    result = adapt_strategy(
        [match],
        {"micro_vwap_reversion": {"entry_threshold": 0.5}},
        {"micro_vwap_reversion": StrategyPolicy(
            "micro_vwap_reversion", {"entry_threshold": (0.1, 1.0)}
        )},
    )
    assert result["recommendations"] == {}
    assert result["rejected_rules"][0]["reason"] == "规律尚未通过验证"


def test_parameter_outside_policy_bounds_is_rejected_not_clamped():
    rule = _validated_rule("test.outside", 90, {"volume_mult": 3.0})
    match = match_rule(rule, {"trend_ok": True}, RuleEvidence(100, 0.8))
    result = adapt_strategy(
        [match],
        {"swing_low": {"volume_mult": 1.0}},
        {"swing_low": StrategyPolicy("swing_low", {"volume_mult": (0.8, 2.0)})},
    )
    assert result["recommendations"]["swing_low"]["volume_mult"] == 1.0
    assert result["auto_parameter_changes"] is False
    assert "超出允许范围" in result["rejected_rules"][0]["reason"]


def test_rule_schema_rejects_unvalidated_parameter_override():
    with pytest.raises(ValueError, match="只有已验证规律"):
        RuleSpec(
            rule_id="bad.rule",
            name="非法规则",
            category="trend",
            description="research规则不能自动改参",
            conditions=(RuleCondition("x", "truthy"),),
            status="research",
            parameter_overrides={"p": 1.0},
        )


def test_unknown_or_missing_feature_never_silently_passes():
    rule = RuleSpec(
        "test.operator", "比较规则", "price", "测试",
        (RuleCondition("value", "gte", 10),),
    )
    assert match_rule(rule, {}).live_triggered is False
    assert match_rule(rule, {"value": "not-a-number"}).live_triggered is False



def test_registry_payload_exposes_research_status_and_capability_boundaries():
    from stock_analysis.behavior import registry_payload

    payload = registry_payload()
    assert payload["summary"]["total"] == len(BUILTIN_RULES)
    assert payload["summary"]["research"] == len(BUILTIN_RULES)
    assert payload["summary"]["validated"] == 0
    assert payload["capabilities"]["history_profile"] is False
    assert payload["capabilities"]["order_execution"] is False
    assert all(item["status"] == "research" for item in payload["rules"])



def test_validated_rule_still_requires_per_bond_historical_evidence():
    rule = _validated_rule("test.no_profile", 90, {"volume_mult": 1.5})
    match = match_rule(rule, {"trend_ok": True})
    result = adapt_strategy(
        [match],
        {"swing_low": {"volume_mult": 1.0}},
        {"swing_low": StrategyPolicy("swing_low", {"volume_mult": (0.8, 2.0)})},
    )
    assert result["recommendations"] == {}
    assert "历史适配证据不足" in result["rejected_rules"][0]["reason"]



def _rule_by_id(rule_id):
    return next(rule for rule in BUILTIN_RULES if rule.rule_id == rule_id)


def test_second_bottom_rule_requires_all_confirmations_and_resistance_room():
    rule = _rule_by_id("rebound.second_bottom_confirmation")
    features = {
        "downtrend_pause_without_reversal": True,
        "second_bottom_confirmed": True,
        "second_test_volume_ratio": 0.82,
        "kdj_oversold": True,
        "macd_turn_up": True,
        "equity_rebound_trend": True,
        "upside_to_left_resistance_pct": 0.025,
    }
    assert match_rule(rule, features).live_triggered is True
    features["second_test_volume_ratio"] = 1.35
    result = match_rule(rule, features)
    assert result.live_triggered is False
    assert "二次探底量能不高于前一基准" in result.failed_conditions


def test_weak_bond_rule_flags_underperformance_and_equity_reversal_dump():
    rule = _rule_by_id("failure.bond_weak_vs_equity_reversal")
    result = match_rule(rule, {
        "bond_relative_strength_vs_equity": -0.025,
        "bond_dumps_on_equity_reversal": True,
    })
    assert result.live_triggered is True
    assert result.strategy_key is None


def test_market_rebound_rule_requires_bond_ma_hold_and_index_confirmation():
    rule = _rule_by_id("trend.ma_hold_with_market_rebound")
    features = {
        "bond_holds_intraday_ma": True,
        "index_kdj_rebound": True,
        "index_macd_red_zone": True,
        "bond_rebound_acceleration": True,
    }
    assert match_rule(rule, features).live_triggered is True
    features["bond_holds_intraday_ma"] = False
    assert match_rule(rule, features).live_triggered is False
