from backend.strategy_v2.application.feature_semantic_mapping import (
    build_legacy_feature_mappings,
    mapping_report,
)
from backend.strategy_v2.domain.builtin_nodes import build_builtin_registry
from backend.strategy_v2.indicators.service import IndicatorService


def test_legacy_mapping_classifies_formula_window_and_unit_differences():
    rows={row.legacy_feature_id:row for row in build_legacy_feature_mappings()}
    assert rows["v1.indicators.macd.hist"].parity == "equivalent"
    assert rows["v1.indicators.kdj.j"].parity == "equivalent"
    assert rows["v1.strategy_lab._vol_ratio"].parity == "different"
    assert rows["v1.strategy_set.vr5"].parity == "v1_only"
    assert rows["v1.strategy_set.pd_rs"].parity == "different"
    assert rows["v1.strategy_set.j15l"].parity == "different"
    assert rows["v1.strategy_set.c15_j"].parity == "not_proven"


def test_legacy_mapping_reports_formula_emission_separately_from_v2_warmup():
    rows={row.legacy_feature_id:row for row in build_legacy_feature_mappings()}
    assert rows["v1.indicators.macd.hist"].legacy_value_emission_bars == 1
    assert rows["v1.indicators.macd.hist"].v2_warmup_bars == 35
    assert rows["v1.indicators.macd.dif"].v2_warmup_bars == 35
    assert rows["v1.indicators.atr"].legacy_value_emission_bars == 1
    assert rows["v1.indicators.atr"].v2_warmup_bars == 14
    assert mapping_report()["total"] == len(rows)


def test_builtin_macd_nodes_use_feature_spec_readiness_thresholds():
    specs={item.feature_id:item for item in IndicatorService().feature_specs}
    registry=build_builtin_registry()
    assert registry.get("indicator.macd_dif.gt",1).warmup_bars == specs["macd_dif"].warmup_bars
    assert registry.get("indicator.macd_dea.gt",1).warmup_bars == specs["macd_dea"].warmup_bars
    assert registry.get("indicator.macd_hist.gt",1).warmup_bars == specs["macd_hist"].warmup_bars
    assert registry.get("series.macd_hist.rising",1).warmup_bars == specs["macd_hist"].warmup_bars
    assert registry.get("series.macd_dif.cross_up.macd_dea",1).warmup_bars == max(
        specs["macd_dif"].warmup_bars, specs["macd_dea"].warmup_bars
    )


def test_native_catalog_mapping_accounts_for_every_registered_feature():
    from backend.strategy_v2.application.feature_semantic_mapping import build_native_catalog_feature_mappings
    from backend.strategy_v2.application.native_feature_catalog import NATIVE_EVALUATOR_FEATURES

    rows=build_native_catalog_feature_mappings()
    assert len(rows) == len(NATIVE_EVALUATOR_FEATURES)
    assert {row.catalog_key for row in rows} == set(NATIVE_EVALUATOR_FEATURES)
    assert any(row.mapping_status == "direct_feature_alias" for row in rows)
    assert any(row.mapping_status == "derived_feature_requires_own_semantics" for row in rows)


def test_every_builtin_indicator_node_matches_feature_unit_and_warmup_contract():
    from backend.strategy_v2.application.feature_semantic_mapping import build_builtin_node_contract_report

    report=build_builtin_node_contract_report()
    assert report["published_nodes"] > 0
    assert report["indicator_inputs"] > 0
    assert any(row["feature_spec_id"] == "stock_bond_relative_strength" for row in report["features"])
    assert report["mismatches"] == []
    assert report["non_indicator_inputs"]


def test_native_catalog_rows_link_to_explicit_v1_feature_contracts():
    from backend.strategy_v2.application.feature_semantic_mapping import build_native_catalog_feature_mappings

    rows = {row.catalog_key: row for row in build_native_catalog_feature_mappings()}
    assert rows["c15_ret"].native_contract_id == "v1.bond.c15.ret"
    assert rows["c15_ret"].native_contract_parity == "not_proven"
    assert rows["j15l"].native_contract_id == "v1.bond.j15l"
    assert rows["j15l"].native_contract_parity == "different"
    assert rows["vr5"].native_contract_id == "v1.bond.vr5"
    assert rows["vr5"].native_contract_parity == "v1_only"
    # The raw 5m open alias must not be confused with an aggregated 15m open.
    assert rows["open"].native_contract_id is None
