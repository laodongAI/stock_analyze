import pytest

from backend.strategy_v2.application.native_feature_catalog import (
    NATIVE_EVALUATOR_FEATURES,
    build_direct_feature_aliases,
    get_native_feature_spec,
    mapping_coverage,
)


def test_catalog_contains_all_entry_exit_evaluator_inputs():
    expected = {
        "c15_age", "c15_breakout_high", "c15_close", "c15_close_prev",
        "c15_d", "c15_d_prev", "c15_j", "c15_j_prev", "c15_k", "c15_k_prev",
        "c15_low_prev", "c15_ma20", "c15_ma5", "c15_mid", "c15_mid_prev",
        "c15_open", "c15_ret", "c15_ret_prev", "c15_vr", "c15_vr_prev",
        "close", "d15l", "d15l_prev", "day_ret", "hist", "hist_prev5",
        "idx_available", "idx_day_ret", "idx_enter_red_vol", "idx_hist5",
        "idx_hist5_prev", "idx_regime15", "idx_vr15", "j15l", "j15l_prev",
        "k15l", "k15l_prev", "low", "mod", "open", "pd_high_mod",
        "pd_late_selloff_streak", "pd_low_mod", "pd_morning_high",
        "pd_pm_rebound_streak", "prev_close5", "prev_low5", "stk_day_ret",
        "stk_hist15", "stk_ret3", "unrealized_pnl_pct", "vr5", "phase",
    }
    assert expected.issubset(NATIVE_EVALUATOR_FEATURES)


def test_direct_aliases_are_explicit_and_asset_scoped():
    aliases = build_direct_feature_aliases(
        symbols={"bond": "123001", "stock": "300001", "index": "399006"},
        required_keys=["j15l", "hist", "idx_hist5", "stk_hist15"],
    )
    assert [(a.output_key, a.asset_type, a.symbol, a.timeframe, a.source_key) for a in aliases] == [
        ("hist", "bond", "123001", "5m", "macd_hist"),
        ("hist_prev5", "bond", "123001", "5m", "prev_macd_hist"),
        ("idx_hist5", "index", "399006", "5m", "macd_hist"),
        ("stk_hist15", "stock", "300001", "15m", "macd_hist"),
    ]


def test_pending_derived_feature_cannot_be_mapped_as_direct():
    with pytest.raises(ValueError, match="native_feature_mapping_not_ready:c15_ma20"):
        build_direct_feature_aliases(
            symbols={"bond": "123001"}, required_keys=["c15_ma20"],
        )


def test_missing_asset_symbol_fails_closed():
    with pytest.raises(ValueError, match="native_feature_symbol_missing:idx_hist5"):
        build_direct_feature_aliases(
            symbols={"bond": "123001"}, required_keys=["idx_hist5"],
        )


def test_unknown_evaluator_key_is_not_silently_ignored():
    with pytest.raises(KeyError, match="native_evaluator_feature_not_catalogued"):
        get_native_feature_spec("made_up_feature")


def test_coverage_report_counts_direct_and_pending_features():
    report = mapping_coverage(["hist", "c15_ma20", "phase"])
    assert report["total"] == 3
    assert report["direct"] == 1
    assert report["derived_pending"] == 1
    assert report["context_pending"] == 1


def test_forming_kdj_and_v1_volume_ratios_are_not_misrepresented_as_indicator_aliases():
    for key in ("j15l", "k15l", "d15l", "c15_j", "c15_vr", "vr5", "idx_vr15"):
        with pytest.raises(ValueError, match=f"native_feature_mapping_not_ready:{key}"):
            build_direct_feature_aliases(
                symbols={"bond": "123001", "index": "399006"},
                required_keys=[key],
            )
