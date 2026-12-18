from dataclasses import FrozenInstanceError
import pytest
from backend.strategy_v2.indicators.feature_specs import FeatureSpec
from backend.strategy_v2.indicators.service import IndicatorService


def _by_id(specs):
    return {spec.feature_id: spec for spec in specs}


def test_feature_specs_cover_all_native_indicator_outputs():
    assert set(_by_id(IndicatorService().feature_specs)) == {
        "macd_dif","macd_dea","macd_hist","kdj_k","kdj_d","kdj_j","rsi","atr",
        "volume_sma","volume_ratio","change_pct","ma5","ma10","ma20","ema12","ema26",
        "stock_bond_relative_strength",
    }


def test_kdj_spec_matches_shared_formula_and_smoothing():
    specs=_by_id(IndicatorService().feature_specs)
    assert specs["kdj_k"].formula == "EMA(RSV(period), span=5, adjust=False)"
    assert dict(specs["kdj_k"].parameters) == {
        "period":9,"k_smoothing_span":5,"d_smoothing_span":5,
    }
    assert "not clamped" in specs["kdj_j"].window_semantics


def test_units_and_volume_provenance_are_explicit():
    specs=_by_id(IndicatorService().feature_specs)
    assert specs["change_pct"].unit == "ratio"
    assert "decimal ratio, not percent points" in specs["change_pct"].window_semantics
    assert specs["volume_ratio"].unit == "ratio"
    assert specs["volume_ratio"].missing_policy == "unknown_if_untrusted"
    assert "unit=手" in specs["volume_ratio"].required_metadata


def test_rolling_windows_include_current_bar_and_document_partial_warmup():
    specs=_by_id(IndicatorService().feature_specs)
    assert "including current bar" in specs["ma20"].window_semantics
    assert specs["ma20"].warmup_bars == 20
    assert "partial windows emit" in specs["ma20"].window_semantics
    assert "includes current bar" in specs["atr"].window_semantics


def test_cross_asset_feature_requires_exact_timestamp_alignment():
    spec=_by_id(IndicatorService().feature_specs)["stock_bond_relative_strength"]
    assert spec.asset_scope == ("bond","stock")
    assert "Exact timestamp matches only" in spec.window_semantics
    assert "no forward-fill" in spec.window_semantics


def test_feature_specs_are_immutable_and_parameterized():
    specs=_by_id(IndicatorService(macd_fast=8,macd_slow=21,macd_signal=5,volume_period=12).feature_specs)
    assert dict(specs["macd_dif"].parameters) == {"fast":8,"slow":21}
    assert specs["volume_ratio"].warmup_bars == 12
    with pytest.raises(FrozenInstanceError):
        specs["macd_dif"].unit = "percent"


def test_invalid_feature_spec_is_rejected():
    with pytest.raises(ValueError, match="warmup_bars"):
        FeatureSpec("bad","1.0.0",("bond",),("close",),("request.timeframe",),
                    "close",(),"price",0,"same bar","invalid")


def test_every_feature_spec_exposes_unit_semantics_and_pending_golden_vector_state():
    specs=IndicatorService().feature_specs
    assert all(spec.unit_semantics for spec in specs)
    assert all(spec.golden_vector_status == "pending" for spec in specs)
    assert all(spec.golden_vector_id is None for spec in specs)
    assert "CNY per 100 face value" in _by_id(specs)["ma20"].unit_semantics
    assert "手 per bar" in _by_id(specs)["volume_sma"].unit_semantics
    assert "unbounded" in _by_id(specs)["kdj_j"].unit_semantics
