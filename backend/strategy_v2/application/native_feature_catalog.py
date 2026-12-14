"""Auditable mapping catalog for V2 native evaluator inputs.

Only DIRECT mappings are eligible for automatic aliases. DERIVED and CONTEXT
inputs remain explicitly blocked until their point-in-time implementation is
reviewed and tested; this module never fabricates fallback values.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from .multi_timeframe_features import FeatureAlias, SUPPORTED_TIMEFRAMES


@dataclass(frozen=True, slots=True)
class NativeFeatureSpec:
    key: str
    status: str
    asset_type: str | None = None
    timeframe: str | None = None
    source_key: str | None = None
    description: str = ""
    dependency: str = ""

    def __post_init__(self) -> None:
        if self.status not in {"direct", "derived_pending", "context_pending"}:
            raise ValueError(f"invalid_feature_mapping_status:{self.status}")
        if self.status == "direct":
            if not all((self.asset_type, self.timeframe, self.source_key)):
                raise ValueError(f"direct_mapping_incomplete:{self.key}")
            if self.asset_type not in {"bond", "stock", "index", "sector"}:
                raise ValueError(f"invalid_asset_type:{self.key}")
            if self.timeframe not in SUPPORTED_TIMEFRAMES:
                raise ValueError(f"invalid_timeframe:{self.key}")
        elif self.asset_type or self.timeframe or self.source_key:
            raise ValueError(f"pending_mapping_must_not_claim_source:{self.key}")


def _direct(key: str, asset: str, timeframe: str, source: str, description: str = "") -> NativeFeatureSpec:
    return NativeFeatureSpec(key, "direct", asset, timeframe, source, description)


def _derived(key: str, description: str, dependency: str) -> NativeFeatureSpec:
    return NativeFeatureSpec(key, "derived_pending", description=description, dependency=dependency)


def _context(key: str, description: str, dependency: str) -> NativeFeatureSpec:
    return NativeFeatureSpec(key, "context_pending", description=description, dependency=dependency)


# Direct aliases rely on IndicatorSnapshot.as_features() names, including prev_*
# history fields. Raw OHLC aliases require the upstream feature snapshot to carry
# raw bar fields under their canonical names; no indicator value is substituted.
_specs = [
    _direct("j15l", "bond", "15m", "kdj_j"),
    _direct("j15l_prev", "bond", "15m", "prev_kdj_j"),
    _direct("k15l", "bond", "15m", "kdj_k"),
    _direct("k15l_prev", "bond", "15m", "prev_kdj_k"),
    _direct("d15l", "bond", "15m", "kdj_d"),
    _direct("d15l_prev", "bond", "15m", "prev_kdj_d"),
    _direct("hist", "bond", "5m", "macd_hist"),
    _direct("hist_prev5", "bond", "5m", "prev_macd_hist"),
    _direct("vr5", "bond", "5m", "volume_ratio"),
    _direct("idx_hist5", "index", "5m", "macd_hist"),
    _direct("idx_hist5_prev", "index", "5m", "prev_macd_hist"),
    _direct("idx_vr15", "index", "15m", "volume_ratio"),
    _direct("stk_hist15", "stock", "15m", "macd_hist"),
    _direct("c15_close", "bond", "15m", "close"),
    _direct("c15_open", "bond", "15m", "open"),
    _derived("c15_close_prev", "previous completed 15m close", "bond 15m close history"),
    _direct("c15_j", "bond", "15m", "kdj_j"),
    _direct("c15_j_prev", "bond", "15m", "prev_kdj_j"),
    _direct("c15_k", "bond", "15m", "kdj_k"),
    _direct("c15_k_prev", "bond", "15m", "prev_kdj_k"),
    _direct("c15_d", "bond", "15m", "kdj_d"),
    _direct("c15_d_prev", "bond", "15m", "prev_kdj_d"),
    _direct("c15_vr", "bond", "15m", "volume_ratio"),
    _direct("c15_vr_prev", "bond", "15m", "prev_volume_ratio"),
    _direct("open", "bond", "5m", "open"),
    _direct("close", "bond", "5m", "close"),
    _direct("low", "bond", "5m", "low"),
    _derived("prev_close5", "previous completed 5m close", "bond 5m close history"),
    _derived("prev_low5", "previous completed 5m low", "bond 5m low history"),
    _derived("c15_ma5", "15m MA5 from completed 15m close history", "bond 15m close series"),
    _derived("c15_ma20", "15m MA20 from completed 15m close history", "bond 15m close series"),
    _derived("c15_breakout_high", "prior-window breakout high excluding current bar", "bond 15m high history"),
    _derived("c15_low_prev", "previous completed 15m swing low", "bond 15m low history and swing policy"),
    _derived("c15_mid", "midpoint of current panic bar range", "bond 15m high and low"),
    _derived("c15_mid_prev", "midpoint of previous panic bar range", "bond 15m prior high and low"),
    _derived("c15_ret", "15m return against prior completed close", "bond 15m close history"),
    _derived("c15_ret_prev", "previous 15m return", "bond 15m close history"),
    _derived("c15_age", "minutes elapsed since source 15m bar close", "market calendar and bar timestamp"),
    _derived("day_ret", "bond session return from prior close", "bond daily/session bars"),
    _derived("stk_day_ret", "underlying stock session return from prior close", "stock daily/session bars"),
    _derived("stk_ret3", "underlying stock three-bar return on aligned timeframe", "stock 5m/15m close history"),
    _derived("idx_day_ret", "market index session return from prior close", "index daily/session bars"),
    _derived("idx_enter_red_vol", "index red-zone entry with volume confirmation", "index MACD state transition and volume"),
    _derived("idx_regime15", "index 15m MACD regime red/green/neutral", "index 15m DIF/DEA or histogram and regime policy"),
    _derived("pd_high_mod", "prior-session intraday high time", "prior session bond intraday bars"),
    _derived("pd_low_mod", "prior-session intraday low time", "prior session bond intraday bars"),
    _derived("pd_late_selloff_streak", "prior-day late selloff state", "prior session intraday bars and V1 rule"),
    _derived("pd_morning_high", "prior-day morning high state", "prior session intraday bars and V1 rule"),
    _derived("pd_pm_rebound_streak", "prior-day afternoon rebound streak", "prior session intraday bars and V1 rule"),
    _context("idx_available", "whether required index data is available and trusted", "index feature snapshot health"),
    _context("phase", "PRE/AT/POST entry phase with exchange-session semantics", "market session clock and forming-15m contract"),
    _context("mod", "local exchange HHMM decision time", "Asia/Shanghai decision timestamp"),
    _context("unrealized_pnl_pct", "position unrealized PnL percent", "paper position ledger mark"),
]

NATIVE_EVALUATOR_FEATURES: dict[str, NativeFeatureSpec] = {item.key: item for item in _specs}


def get_native_feature_spec(key: str) -> NativeFeatureSpec:
    try:
        return NATIVE_EVALUATOR_FEATURES[key]
    except KeyError as exc:
        raise KeyError(f"native_evaluator_feature_not_catalogued:{key}") from exc


def build_direct_feature_aliases(
    *, symbols: dict[str, str], required_keys: Iterable[str],
) -> tuple[FeatureAlias, ...]:
    """Build aliases only for fully specified direct mappings.

    Symbols are supplied by the caller per asset type (bond/stock/index/sector).
    Pending derived/context features raise an error rather than silently passing.
    """
    aliases: list[FeatureAlias] = []
    for key in required_keys:
        spec = get_native_feature_spec(key)
        if spec.status != "direct":
            raise ValueError(f"native_feature_mapping_not_ready:{key}:{spec.status}")
        symbol = symbols.get(spec.asset_type or "")
        if not symbol:
            raise ValueError(f"native_feature_symbol_missing:{key}:{spec.asset_type}")
        aliases.append(FeatureAlias(
            output_key=spec.key,
            asset_type=spec.asset_type or "",
            symbol=symbol,
            timeframe=spec.timeframe or "",
            source_key=spec.source_key or "",
        ))
    return tuple(aliases)


def mapping_coverage(required_keys: Iterable[str]) -> dict[str, object]:
    rows = []
    for key in required_keys:
        spec = get_native_feature_spec(key)
        rows.append({
            "key": key,
            "status": spec.status,
            "asset_type": spec.asset_type,
            "timeframe": spec.timeframe,
            "source_key": spec.source_key,
            "description": spec.description,
            "dependency": spec.dependency,
        })
    return {
        "total": len(rows),
        "direct": sum(row["status"] == "direct" for row in rows),
        "derived_pending": sum(row["status"] == "derived_pending" for row in rows),
        "context_pending": sum(row["status"] == "context_pending" for row in rows),
        "features": rows,
    }
