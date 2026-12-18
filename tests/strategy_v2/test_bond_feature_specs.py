from pathlib import Path
import json

from backend.strategy_v2.domain.type_checker import DEFAULT_FEATURE_TYPES
from backend.strategy_v2.indicators.feature_specs import (
    build_all_feature_specs, build_point_in_time_bond_feature_specs,
)


def test_point_in_time_bond_feature_specs_are_typed_and_pending_verification():
    specs = build_point_in_time_bond_feature_specs()
    by_id = {item.feature_id: item for item in specs}
    expected = {
        "days_to_maturity_calendar", "bid_ask_spread_bps", "double_low",
        "conversion_value", "redeem_days_to_last_trade_calendar",
        "redeem_days_to_redemption_calendar", "redeem_days_to_last_trade_trading",
        "redeem_days_to_redemption_trading",
    }
    assert set(by_id) == expected
    assert by_id["days_to_maturity_calendar"].unit == "calendar_day"
    assert by_id["bid_ask_spread_bps"].unit == "bps"
    assert by_id["double_low"].unit == "bond_price_plus_premium_points"
    assert by_id["conversion_value"].unit == "CNY_per_100_face"
    assert all(item.requires_completed_bar is False for item in specs)
    assert all(item.golden_vector_status == "pending" for item in specs)
    vector_path = Path(__file__).parent / "fixtures" / "bond_point_in_time_golden_vectors.json"
    vector = json.loads(vector_path.read_text(encoding="utf-8"))
    for item in specs:
        assert item.golden_vector_id == vector["feature_vectors"][item.feature_id]["golden_vector_id"]
    all_specs = build_all_feature_specs()
    assert len({item.feature_id for item in all_specs}) == len(all_specs)


def test_unverified_point_in_time_features_are_not_exposed_to_strategy_expressions():
    gated = {
        "days_to_maturity_calendar", "bid_ask_spread_bps", "double_low",
        "conversion_value", "redeem_days_to_last_trade_calendar",
        "redeem_days_to_redemption_calendar", "redeem_days_to_last_trade_trading",
        "redeem_days_to_redemption_trading", "is_resale_active",
    }
    assert gated.isdisjoint(DEFAULT_FEATURE_TYPES)
