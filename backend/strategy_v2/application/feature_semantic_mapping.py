"""Auditable V1-to-V2 feature semantic mappings.

A mapping never implies that two fields are interchangeable merely because
their names resemble one another. Formula parity, readiness, units and window
semantics are recorded independently.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from backend.strategy_v2.indicators.feature_specs import (
    FeatureSpec,
    build_indicator_feature_specs,
)
from backend.strategy_v2.domain.builtin_nodes import build_builtin_registry
from backend.strategy_v2.application.native_feature_catalog import NATIVE_EVALUATOR_FEATURES
from backend.strategy_v2.application.native_feature_contracts import (
    NATIVE_FEATURE_CONTRACTS,
)

Parity = Literal["equivalent", "different", "not_proven", "v1_only", "v2_only"]


@dataclass(frozen=True, slots=True)
class LegacyFeatureMapping:
    legacy_feature_id: str
    feature_id: str | None
    parity: Parity
    legacy_formula: str
    legacy_unit: str
    legacy_value_emission_bars: int | None
    legacy_window_semantics: str
    v2_unit: str | None
    v2_warmup_bars: int | None
    v2_window_semantics: str | None
    evidence: str
    compatibility_notes: str


# These rows refer to the shared V1 pandas facade and to the V1 strategy
# builders where their volume/relative-strength fields have distinct meanings.
_BASE_MAPPINGS: tuple[LegacyFeatureMapping, ...] = (
    LegacyFeatureMapping(
        "v1.indicators.macd.dif", "macd_dif", "equivalent",
        "EMA(close,12,adjust=False)-EMA(close,26,adjust=False)", "source_price",
        1, "Recursive EMA emits from first close; no formula-level min_periods.",
        "price", 35,
        "The V2 snapshot-wide readiness gate requires slow+signal bars even though DIF emits from the first close.",
        "backend/domains/market/indicators.py::macd; backend/domains/market/indicator_math.py::macd_values",
        "Formula parity. Both emit early numeric values; V2 strategy nodes honor the snapshot-wide slow+signal readiness gate.",
    ),
    LegacyFeatureMapping(
        "v1.indicators.macd.dea", "macd_dea", "equivalent",
        "EMA(DIF,9,adjust=False)", "source_price", 1,
        "Recursive EMA emits from first available DIF.",
        "price", 35, "Readiness requires slow+signal bars (26+9).",
        "backend/domains/market/indicators.py::macd; backend/domains/market/indicator_math.py::macd_values",
        "V2 builtin node warmup was 34 while the service requires 35; corrected by this migration series.",
    ),
    LegacyFeatureMapping(
        "v1.indicators.macd.hist", "macd_hist", "equivalent",
        "2*(DIF-DEA)", "source_price", 1,
        "Same-bar DIF minus DEA multiplied by two; values emit from first available bar.",
        "price", 35, "Same-bar histogram; readiness requires 26+9 completed bars.",
        "backend/domains/market/indicators.py::macd; backend/domains/market/indicator_math.py::macd_values",
        "Formula parity; readiness differs. No percent conversion is allowed.",
    ),
    LegacyFeatureMapping(
        "v1.indicators.kdj.k", "kdj_k", "equivalent",
        "EMA(RSV(n),span=5,adjust=False)", "indicator_points", 1,
        "RSV rolling window includes current bar and partial initial window.",
        "index", 9, "Current bar plus prior n-1 bars; readiness threshold n.",
        "backend/domains/market/indicators.py::kdj; backend/domains/market/indicator_math.py::kdj_values",
        "Formula is shared. K is bounded by the RSV/EMA range [0,100].",
    ),
    LegacyFeatureMapping(
        "v1.indicators.kdj.d", "kdj_d", "equivalent",
        "EMA(K,span=5,adjust=False)", "indicator_points", 1,
        "Recursive EMA over K; emits from first RSV.",
        "index", 9, "Recursive EMA span 5 over K; readiness threshold n.",
        "backend/domains/market/indicators.py::kdj; backend/domains/market/indicator_math.py::kdj_values",
        "Formula is shared; warmup gating is a V2 readiness contract.",
    ),
    LegacyFeatureMapping(
        "v1.indicators.kdj.j", "kdj_j", "equivalent",
        "3*K-2*D", "indicator_points", 1,
        "Same-bar K and D; J is not clamped.",
        "index", 9, "Same-bar K/D; J may be below 0 or above 100.",
        "backend/domains/market/indicators.py::kdj; backend/domains/market/indicator_math.py::kdj_values",
        "Do not apply a 0..100 range check to J.",
    ),
    LegacyFeatureMapping(
        "v1.indicators.rsi", "rsi", "equivalent",
        "Wilder EWM RSI; zero average loss => 50", "indicator_points", 1,
        "First close has no delta; shared facade emits fallback 50 when the average is unavailable/zero.",
        "index", 15, "Period 14 requires 15 closes for V2 readiness.",
        "backend/domains/market/indicators.py::rsi; backend/domains/market/indicator_math.py::rsi_values",
        "Formula parity; early V1 numeric fallback must not be treated as warmed-up V2 input.",
    ),
    LegacyFeatureMapping(
        "v1.indicators.atr", "atr", "equivalent",
        "SMA(TrueRange,n,min_periods=1)", "source_price", 1,
        "TrueRange includes prior-close gaps; partial rolling window emits values.",
        "price", 14, "Trailing n TrueRange values including current bar; partial values emit.",
        "backend/domains/market/indicators.py::atr; backend/domains/market/indicator_math.py::atr_values",
        "Formula parity; output unit inherits asset price scale.",
    ),
    LegacyFeatureMapping(
        "v1.strategy_lab._vol_ratio", "volume_ratio", "different",
        "volume[t] / mean(volume[t-30:t])", "dimensionless_ratio", 6,
        "Prior 30 bars only; current bar excluded; min_periods=5.",
        "ratio", 20, "Trailing 20 bars includes current bar; trusted per-bar volume in 手 only.",
        "backend/stock_analysis/strategy_lab.py::_vol_ratio; backend/strategy_v2/indicators/service.py::calculate",
        "Not interchangeable. Preserve V1 as a separately versioned feature if migrated.",
    ),
    LegacyFeatureMapping(
        "v1.strategy_set.vr5", None, "v1_only",
        "Same-clock-slot volume ratio with rolling-median fallback", "dimensionless_ratio",
        None, "Groups prior volume by exchange HHMM; not a simple trailing window.",
        None, None, None,
        "backend/strategy_v2/application/native_feature_catalog.py::vr5",
        "Requires session-clock grouping and its own historical contract; never alias to volume_ratio.",
    ),
    LegacyFeatureMapping(
        "v1.strategy_set.c15_vr", None, "v1_only",
        "15m same-clock-slot volume ratio", "dimensionless_ratio", None,
        "Aggregated 5m volume by V1 15m bucket then prior-session slot history.",
        None, None, None,
        "backend/strategy_v2/application/native_feature_catalog.py::c15_vr",
        "Not equivalent to the V2 20-bar rolling volume ratio.",
    ),
    LegacyFeatureMapping(
        "v1.strategy_set.idx_vr15", None, "v1_only",
        "Index 15m same-clock-slot volume ratio", "dimensionless_ratio", None,
        "Aggregated index 5m volume and prior same-clock-slot median; provenance-gated.",
        None, None, None,
        "backend/strategy_v2/application/native_feature_catalog.py::idx_vr15",
        "Keep a distinct feature ID and unit/provenance contract.",
    ),
    LegacyFeatureMapping(
        "v1.strategy_set.pd_rs", "stock_bond_relative_strength", "different",
        "Prior-day bond return minus index return", "dimensionless_ratio", None,
        "Prior-session daily cross-asset return difference; uses index, not underlying stock.",
        "ratio", 2,
        "N-bar bond return minus underlying-stock return; exact timestamp alignment, no forward-fill; default period=1 needs two aligned bars.",
        "backend/strategy_v2/application/native_feature_catalog.py::pd_rs; backend/strategy_v2/indicators/service.py::stock_bond_relative_strength",
        "Different asset pair and horizon; never map automatically.",
    ),
    LegacyFeatureMapping(
        "v1.strategy_set.j15l", "kdj_j", "different",
        "Forming 15m KDJ J reconstructed at each 5m decision point", "indicator_points", None,
        "Depends on PRE/AT/POST phase and current incomplete 15m bucket OHLC.",
        "index", 9, "FeatureSpec requires completed bars only.",
        "backend/strategy_v2/application/native_feature_catalog.py::j15l; backend/strategy_v2/indicators/contracts.py::Bar",
        "A completed-bar KDJ spec cannot replace a forming-bar feature; keep a separately versioned forming-bar spec.",
    ),
    LegacyFeatureMapping(
        "v1.strategy_set.c15_j", "kdj_j", "not_proven",
        "KDJ J on completed 15m bars aggregated from 5m", "indicator_points", None,
        "V1 5m-to-15m bucket boundary and history aggregation must match exactly.",
        "index", 9, "V2 FeatureSpec runs on request timeframe; no implicit 5m aggregation.",
        "backend/strategy_v2/application/native_feature_catalog.py::c15_j",
        "Requires cross-timeframe aggregation golden vectors before parity can be claimed.",
    ),
    LegacyFeatureMapping(
        "v1.strategy_set.hist", "macd_hist", "not_proven",
        "MACD histogram from completed 5m bond bars", "source_price", None,
        "V1 alias hist is bound to 5m completed bond bars.",
        "price", 35, "V2 feature is request-timeframe scoped.",
        "backend/strategy_v2/application/native_feature_catalog.py::hist",
        "Formula is shared, but timeframe, source history and bar-boundary parity need replay evidence.",
    ),
    LegacyFeatureMapping(
        "v1.strategy_set.idx_hist15", "macd_hist", "not_proven",
        "MACD histogram on index 15m bars aggregated from 5m", "source_price", None,
        "V1 aggregates 5m index bars into completed 15m buckets.",
        "price", 35, "V2 FeatureSpec needs a request whose timeframe is 15m.",
        "backend/strategy_v2/application/native_feature_catalog.py::idx_hist15",
        "Needs aggregation and timestamp-boundary parity evidence.",
    ),
)

def build_legacy_feature_mappings() -> tuple[LegacyFeatureMapping, ...]:
    """Return immutable, explicit semantic comparisons for legacy feature IDs."""
    return _BASE_MAPPINGS


def mapping_report() -> dict[str, object]:
    rows = build_legacy_feature_mappings()
    return {
        "total": len(rows),
        "equivalent": sum(row.parity == "equivalent" for row in rows),
        "different": sum(row.parity == "different" for row in rows),
        "not_proven": sum(row.parity == "not_proven" for row in rows),
        "v1_only": sum(row.parity == "v1_only" for row in rows),
        "v2_only": sum(row.parity == "v2_only" for row in rows),
        "features": rows,
    }





@dataclass(frozen=True, slots=True)
class NativeCatalogFeatureMapping:
    catalog_key: str
    catalog_status: str
    asset_type: str | None
    timeframe: str | None
    source_key: str | None
    feature_id: str | None
    series_offset: int
    mapping_status: str
    unit: str | None
    warmup_bars: int | None
    dependency: str
    native_contract_id: str | None = None
    native_contract_parity: str | None = None


_NATIVE_CATALOG_CONTRACT_IDS = {
    "c15_open": "v1.bond.15m.open",
    "c15_close": "v1.bond.15m.close",
    "c15_ret": "v1.bond.c15.ret",
    "c15_mid": "v1.bond.c15.mid",
    "c15_ma5": "v1.bond.c15.ma5",
    "c15_ma20": "v1.bond.c15.ma20",
    "c15_breakout_high": "v1.bond.c15.breakout_high",
    "c15_low_prev": "v1.bond.c15.low_prev",
    "c15_age": "v1.bond.c15.age",
    "j15l": "v1.bond.j15l",
    "k15l": "v1.bond.k15l",
    "d15l": "v1.bond.d15l",
    "c15_j": "v1.bond.c15.j",
    "c15_k": "v1.bond.c15.k",
    "c15_d": "v1.bond.c15.d",
    "vr5": "v1.bond.vr5",
    "c15_vr": "v1.bond.c15.vr",
}


def build_native_catalog_feature_mappings(
    feature_specs: tuple[FeatureSpec, ...] | None = None,
) -> tuple[NativeCatalogFeatureMapping, ...]:
    """Account for every native evaluator feature without guessing derived aliases."""
    specs = {item.feature_id: item for item in (feature_specs or build_indicator_feature_specs())}
    rows = []
    for key, item in sorted(NATIVE_EVALUATOR_FEATURES.items()):
        feature_id = None
        offset = 0
        status = "derived_or_context_contract"
        unit = None
        warmup = None
        if item.status == "direct" and item.source_key:
            candidate = item.source_key
            if candidate.startswith("prev_"):
                candidate = candidate[5:]
                offset = -1
            if candidate in specs:
                feature_id = candidate
                status = "direct_feature_alias"
                unit = specs[candidate].unit
                warmup = specs[candidate].warmup_bars
            elif candidate in {"open", "high", "low", "close", "volume", "amount"}:
                status = "raw_market_bar_field"
            else:
                status = "direct_non_indicator_field"
        elif item.status in {"derived", "derived_pending"}:
            status = "derived_feature_requires_own_semantics"
        elif item.status in {"context", "context_pending"}:
            status = "runtime_context_not_indicator"
        contract_id = _NATIVE_CATALOG_CONTRACT_IDS.get(key)
        contract = NATIVE_FEATURE_CONTRACTS.get(contract_id or "")
        rows.append(NativeCatalogFeatureMapping(
            catalog_key=key, catalog_status=item.status,
            asset_type=item.asset_type, timeframe=item.timeframe,
            source_key=item.source_key, feature_id=feature_id,
            series_offset=offset, mapping_status=status, unit=unit,
            warmup_bars=warmup, dependency=item.dependency,
            native_contract_id=contract.feature_id if contract else None,
            native_contract_parity=contract.parity if contract else None,
        ))
    return tuple(rows)


def build_builtin_node_contract_report(
    feature_specs: tuple[FeatureSpec, ...] | None = None,
) -> dict[str, object]:
    """Compare every published built-in node input with its FeatureSpec contract."""
    specs = {item.feature_id: item for item in (feature_specs or build_indicator_feature_specs())}
    registry = build_builtin_registry()
    indicator_inputs = []
    non_indicator_inputs = []
    mismatches = []
    for node in registry.list_definitions():
        for key in node.required_features:
            base = key[5:] if key.startswith("prev_") else key
            spec = specs.get(base)
            if spec is None:
                for prefix in ("stock_", "index_", "sector_"):
                    if base.startswith(prefix):
                        candidate = base[len(prefix):]
                        spec = specs.get(candidate)
                        if spec is not None:
                            base = candidate
                            break
            if spec is None:
                non_indicator_inputs.append({"node_id": node.node_id, "feature": key})
                continue
            row = {
                "node_id": node.node_id, "feature": key,
                "feature_spec_id": spec.feature_id,
                "node_unit": node.input_units.get(key), "feature_unit": spec.unit,
                "node_warmup_bars": node.warmup_bars,
                "feature_warmup_bars": spec.warmup_bars,
            }
            indicator_inputs.append(row)
            if row["node_unit"] != spec.unit or node.warmup_bars != spec.warmup_bars:
                mismatches.append(row)
    return {
        "published_nodes": len(registry.list_definitions()),
        "indicator_inputs": len(indicator_inputs),
        "non_indicator_inputs": len(non_indicator_inputs),
        "mismatches": mismatches,
        "features": indicator_inputs,
        "non_indicator": non_indicator_inputs,
    }


def complete_mapping_inventory() -> dict[str, object]:
    """Return explicit V1 legacy, V2 native-catalog and built-in-node coverage."""
    legacy = mapping_report()
    native = build_native_catalog_feature_mappings()
    nodes = build_builtin_node_contract_report()
    return {
        "legacy_semantic_rows": legacy,
        "native_catalog": {
            "total": len(native),
            "direct_feature_aliases": sum(x.mapping_status == "direct_feature_alias" for x in native),
            "raw_market_bar_fields": sum(x.mapping_status == "raw_market_bar_field" for x in native),
            "derived_contract_required": sum(x.mapping_status == "derived_feature_requires_own_semantics" for x in native),
            "runtime_context": sum(x.mapping_status == "runtime_context_not_indicator" for x in native),
            "direct_non_indicator": sum(x.mapping_status == "direct_non_indicator_field" for x in native),
            "features": native,
        },
        "builtin_node_contracts": nodes,
    }


__all__ = [
    "LegacyFeatureMapping", "NativeCatalogFeatureMapping",
    "build_legacy_feature_mappings", "mapping_report",
    "build_native_catalog_feature_mappings", "build_builtin_node_contract_report",
    "complete_mapping_inventory",
]
