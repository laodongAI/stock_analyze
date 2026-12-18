from backend.strategy_v2.indicators.feature_specs import build_all_feature_specs, build_point_in_time_bond_feature_specs


def test_point_in_time_bond_feature_specs_are_typed_and_not_golden_verified():
    specs = build_point_in_time_bond_feature_specs()
    by_id = {item.feature_id: item for item in specs}
    assert set(by_id) == {"days_to_maturity_calendar", "bid_ask_spread_bps"}
    assert by_id["days_to_maturity_calendar"].unit == "calendar_day"
    assert by_id["bid_ask_spread_bps"].unit == "bps"
    assert all(item.requires_completed_bar is False for item in specs)
    assert all(item.golden_vector_status == "pending" for item in specs)
    all_specs = build_all_feature_specs()
    assert len({item.feature_id for item in all_specs}) == len(all_specs)
