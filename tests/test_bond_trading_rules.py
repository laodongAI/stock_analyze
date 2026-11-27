from datetime import date
from stock_analysis.bond_trading_rules import (
    RuleContext,
    evaluate_order_rules,
    resolve_exchange,
    validate_quantity,
)


def test_exchange_resolution_uses_explicit_value_then_code_prefix():
    assert resolve_exchange("118062") == "SSE"
    assert resolve_exchange("123456") == "SZSE"
    assert resolve_exchange("118062", "szse") == "SZSE"
    assert resolve_exchange("999999") is None


def test_buy_quantity_must_be_ten_bonds_or_multiple():
    assert validate_quantity("123456", "buy", 10)["allowed"] is True
    result = validate_quantity("123456", "buy", 5)
    assert result["allowed"] is False
    assert "10张" in result["reason"]


def test_sse_sell_quantity_requires_ten_bond_multiple():
    assert validate_quantity("118062", "sell", 20)["allowed"] is True
    assert validate_quantity("118062", "sell", 5, 5)["allowed"] is False


def test_szse_sell_can_dispose_entire_odd_lot_balance_once():
    assert validate_quantity("123456", "sell", 5, 5)["allowed"] is True
    assert validate_quantity("123456", "sell", 5, 15)["allowed"] is False
    assert validate_quantity("123456", "sell", 15, 15)["allowed"] is True


def test_single_order_maximum_is_one_hundred_million_face_value():
    assert validate_quantity("123456", "buy", 1_000_000)["allowed"] is True
    assert validate_quantity("123456", "buy", 1_000_010)["allowed"] is False


def test_non_first_day_uses_twenty_percent_previous_close_band():
    result = evaluate_order_rules(RuleContext(
        code="118062", side="buy", trade_date=date(2026, 11, 27),
        listing_date=date(2024, 1, 1), price="120.001", quantity=10,
        previous_close="100", market_phase="continuous",
        trading_status="normal"))
    assert result["status"] == "blocked"
    assert result["daily_price_range"] == ("80.000", "120.000")
    assert any("涨跌幅范围" in item for item in result["blockers"])


def test_first_day_daily_band_is_56_7_to_157_3_percent_of_issue_price():
    result = evaluate_order_rules(RuleContext(
        code="123456", side="buy", trade_date=date(2026, 11, 27),
        listing_date=date(2026, 11, 27), issue_price="100",
        price="157.300", quantity=10, market_phase="opening_auction",
        trading_status="normal"))
    assert result["status"] == "clear"
    assert result["daily_price_range"] == ("56.700", "157.300")
    assert result["effective_price_range"] == ("70.000", "130.000")


def test_first_day_opening_auction_range_is_thirty_percent():
    result = evaluate_order_rules(RuleContext(
        code="118062", side="buy", trade_date=date(2026, 11, 27),
        listing_date=date(2026, 11, 27), issue_price="100",
        price="130.001", quantity=10, market_phase="opening_auction",
        trading_status="normal"))
    assert result["status"] == "blocked"
    assert any("当前阶段有效申报范围" in item for item in result["blockers"])


def test_sse_first_day_continuous_uses_best_bid_and_ask_price_cage():
    allowed = evaluate_order_rules(RuleContext(
        code="118062", side="buy", trade_date=date(2026, 11, 27),
        listing_date=date(2026, 11, 27), issue_price="100",
        price="112.200", quantity=10, market_phase="continuous",
        best_bid="100", best_ask="102", trading_status="normal"))
    rejected = evaluate_order_rules(RuleContext(
        code="118062", side="buy", trade_date=date(2026, 11, 27),
        listing_date=date(2026, 11, 27), issue_price="100",
        price="112.201", quantity=10, market_phase="continuous",
        best_bid="100", best_ask="102", trading_status="normal"))
    assert allowed["status"] == "clear"
    assert allowed["effective_price_range"] == ("90.000", "112.200")
    assert rejected["status"] == "blocked"


def test_szse_first_day_continuous_uses_latest_trade_plus_minus_ten_percent():
    result = evaluate_order_rules(RuleContext(
        code="123456", side="buy", trade_date=date(2026, 11, 27),
        listing_date=date(2026, 11, 27), issue_price="100",
        price="121.001", quantity=10, market_phase="continuous",
        latest_price="110", trading_status="normal"))
    assert result["effective_price_range"] == ("99.000", "121.000")
    assert result["status"] == "blocked"


def test_unknown_price_cage_inputs_are_review_required_not_assumed_safe():
    result = evaluate_order_rules(RuleContext(
        code="118062", side="buy", trade_date=date(2026, 11, 27),
        listing_date=date(2026, 11, 27), issue_price="100",
        price="100", quantity=10, market_phase="continuous",
        trading_status="normal"))
    assert result["allowed"] is False
    assert result["status"] == "review_required"
    assert "上交所首日连续竞价盘口最优买卖价" in result["missing_fields"]


def test_unknown_exchange_or_reference_price_requires_review():
    result = evaluate_order_rules(RuleContext(
        code="999999", side="buy", trade_date=date(2026, 11, 27),
        listing_date=date(2024, 1, 1), price="100", quantity=10,
        market_phase="continuous", trading_status="normal"))
    assert result["status"] == "review_required"
    assert "交易所" in result["missing_fields"]
    assert "前收盘价" in result["missing_fields"]


def test_suspended_or_temporary_halted_security_is_blocked():
    result = evaluate_order_rules(RuleContext(
        code="123456", side="sell", trade_date=date(2026, 11, 27),
        listing_date=date(2024, 1, 1), price="100", quantity=10,
        previous_close="100", market_phase="continuous",
        trading_status="temporary_halt"))
    assert result["status"] == "blocked"
    assert any("停牌" in item for item in result["blockers"])


def test_price_tick_must_be_exactly_one_mill():
    result = evaluate_order_rules(RuleContext(
        code="123456", side="buy", trade_date=date(2026, 11, 27),
        listing_date=date(2024, 1, 1), price="100.0001", quantity=10,
        previous_close="100", market_phase="continuous",
        trading_status="normal"))
    assert result["status"] == "blocked"
    assert any("0.001" in item for item in result["blockers"])


def test_fractional_bond_quantity_is_rejected_not_truncated():
    result = validate_quantity("123456", "buy", 10.5)
    assert result["allowed"] is False
    assert "整数张" in result["reason"]


def test_unknown_trading_status_requires_review():
    result = evaluate_order_rules(RuleContext(
        code="123456", side="buy", trade_date=date(2026, 11, 27),
        listing_date=date(2024, 1, 1), price="100", quantity=10,
        previous_close="100", market_phase="continuous",
        trading_status="unverified"))
    assert result["allowed"] is False
    assert result["status"] == "review_required"
    assert "交易所实时停复牌状态" in result["missing_fields"]


def test_future_listing_date_blocks_order():
    result = evaluate_order_rules(RuleContext(
        code="123456", side="buy", trade_date=date(2026, 11, 27),
        listing_date=date(2026, 11, 30), price="100", quantity=10,
        previous_close="100", market_phase="continuous",
        trading_status="normal"))
    assert result["status"] == "blocked"
    assert any("尚未上市" in item for item in result["blockers"])
