"""Auditable mapping catalog for V2 native evaluator inputs.

Only DIRECT mappings are eligible for automatic aliases. DERIVED/CONTEXT entries
are produced by dedicated point-in-time builders; pending entries remain blocked.
This module never fabricates fallback values.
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
        if self.status not in {"direct", "derived", "derived_pending", "context", "context_pending"}:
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


def _derived_ready(key: str, description: str, dependency: str) -> NativeFeatureSpec:
    return NativeFeatureSpec(key, "derived", description=description, dependency=dependency)


def _context(key: str, description: str, dependency: str) -> NativeFeatureSpec:
    return NativeFeatureSpec(key, "context_pending", description=description, dependency=dependency)


def _context_ready(key: str, description: str, dependency: str) -> NativeFeatureSpec:
    return NativeFeatureSpec(key, "context", description=description, dependency=dependency)


# Direct aliases rely on IndicatorSnapshot.as_features() names, including prev_*
# history fields. Raw OHLC aliases require the upstream feature snapshot to carry
# raw bar fields under their canonical names; no indicator value is substituted.
_specs = [
    _derived_ready("j15l", "V1 forming-15m KDJ value at each 5m decision point", "previous completed 15m KDJ state + current 5m bucket OHLC; PRE/AT/POST phase"),
    _derived_ready("j15l_prev", "V1 forming-15m KDJ previous-state value", "completed 15m KDJ state and current bucket phase"),
    _derived_ready("k15l", "V1 forming-15m KDJ K value", "previous completed 15m KDJ state + current 5m bucket OHLC"),
    _derived_ready("k15l_prev", "V1 forming-15m previous K value", "completed 15m KDJ state and current bucket phase"),
    _derived_ready("d15l", "V1 forming-15m KDJ D value", "previous completed 15m KDJ state + current 5m bucket OHLC"),
    _derived_ready("d15l_prev", "V1 forming-15m previous D value", "completed 15m KDJ state and current bucket phase"),
    _direct("dif5", "bond", "5m", "macd_dif"),
    _direct("dea5", "bond", "5m", "macd_dea"),
    _direct("hist", "bond", "5m", "macd_hist"),
    _direct("hist_prev5", "bond", "5m", "prev_macd_hist"),
    _derived_ready("sel_amount5", "V1 median traded value over the prior five sessions", "strategy_set_rules._selection_features: median of prior five daily sums(close*volume)"),
    _derived_ready("sel_above_ratio", "V1 above-MA20 ratio over prior two sessions", "15m close>=MA20; rolling 16 bars with min_periods=8; last row of previous two sessions"),
    _derived_ready("sel_hist_days", "V1 count of completed history sessions before decision day", "strategy_set_rules._selection_features distinct prior session count"),
    _derived_ready("vr5", "V1 same-clock-slot volume ratio with rolling-median fallback", "bond 5m volume history grouped by exchange HHMM"),
    _direct("idx_hist5", "index", "5m", "macd_hist"),
    _direct("idx_hist5_prev", "index", "5m", "prev_macd_hist"),
    _derived_ready("idx_vr15", "V1 index 15m same-clock-slot volume ratio when volume provenance is trusted", "index 5m volume aggregated into completed 15m buckets; prior same-clock-slot median"),
    _derived_ready("stk_hist5", "V1 underlying-stock 5m MACD histogram", "stock 5m MACD(12,26,9)"),
    _derived_ready("stk_bar_up", "underlying stock latest completed 5m close above open", "stock 5m OHLC"),
    _derived_ready("stk_close", "underlying stock latest completed 5m close", "stock 5m OHLC"),
    _derived_ready("stk_hist15", "V1 underlying-stock 15m MACD histogram", "stock 5m bars aggregated into completed V1 15m buckets; MACD(12,26,9)"),
    _derived_ready("idx_hist15", "V1 index completed 15m MACD histogram", "index 5m bars aggregated into completed V1 15m buckets; MACD(12,26,9)"),
    _derived_ready("idx_hist15_prev", "previous completed index 15m MACD histogram", "previous completed index 15m MACD(12,26,9)"),
    _derived_ready("c15_close", "V1 completed 15m close aggregated from 5m bars", "bond 5m OHLCV and V1 bucket-end convention"),
    _derived_ready("c15_open", "V1 completed 15m open aggregated from 5m bars", "bond 5m OHLCV and V1 bucket-end convention"),
    _derived_ready("c15_close_prev", "previous completed 15m close", "bond 15m close history"),
    _derived_ready("c15_j", "V1 completed 15m KDJ J", "V1 aggregate_15m_from_5m + KDJ smoothing"),
    _derived_ready("c15_j_prev", "previous V1 completed 15m KDJ J", "V1 aggregate_15m_from_5m + KDJ history"),
    _derived_ready("c15_k", "V1 completed 15m KDJ K", "V1 aggregate_15m_from_5m + KDJ smoothing"),
    _derived_ready("c15_k_prev", "previous V1 completed 15m KDJ K", "V1 aggregate_15m_from_5m + KDJ history"),
    _derived_ready("c15_d", "V1 completed 15m KDJ D", "V1 aggregate_15m_from_5m + KDJ smoothing"),
    _derived_ready("c15_d_prev", "previous V1 completed 15m KDJ D", "V1 aggregate_15m_from_5m + KDJ history"),
    _derived_ready("c15_vr", "V1 15m same-clock-slot volume ratio with rolling-median fallback", "bond 5m volume aggregated into 15m buckets and prior-session slot history"),
    _derived_ready("c15_vr_prev", "previous V1 completed 15m volume ratio", "prior 15m slot/rolling median volume history"),
    _direct("open", "bond", "5m", "open"),
    _direct("close", "bond", "5m", "close"),
    _direct("low", "bond", "5m", "low"),
    _derived_ready("prev_close5", "previous completed 5m close", "bond 5m close history"),
    _derived_ready("prev_low5", "previous completed 5m low", "bond 5m low history"),
    _derived_ready("c15_ma5", "15m MA5 from completed 15m close history", "bond 15m close series"),
    _derived_ready("c15_ma20", "15m MA20 from completed 15m close history", "bond 15m close series"),
    _derived_ready("c15_breakout_high", "V1 prior 8-bar high maximum excluding current 15m bar", "completed 15m high series"),
    _derived_ready("c15_low_prev", "immediately previous completed 15m low (V1 semantics)", "completed 15m low series"),
    _derived_ready("c15_mid", "V1 midpoint (15m open + 15m close) / 2", "bond 5m OHLCV aggregated into completed 15m bars"),
    _derived_ready("c15_mid_prev", "previous V1 midpoint (15m open + 15m close) / 2", "previous completed 15m OHLCV"),
    _derived_ready("c15_ret", "V1 15m close/open return", "bond 5m OHLCV aggregated into completed 15m bars"),
    _derived_ready("c15_ret_prev", "previous V1 15m close/open return", "previous completed 15m OHLCV"),
    _derived_ready("c15_age", "minutes elapsed since source 15m bar close", "market calendar and bar timestamp"),
    _derived_ready("day_ret", "bond session return from prior close", "bond daily/session bars"),
    _derived_ready("stk_day_ret", "underlying stock session return from prior close", "stock daily/session bars"),
    _derived("stk_ret3", "underlying stock three-bar return on aligned timeframe", "stock 5m/15m close history"),
    _derived_ready("idx_day_ret", "market index session return from prior close", "index daily/session bars"),
    _derived_ready("idx_enter_red_vol", "index 15m MACD histogram crosses into red with trusted volume confirmation", "index 15m histogram prior/current transition and trusted idx_vr15"),
    _derived_ready("idx_regime15", "index 15m MACD histogram regime red/green/neutral", "index 5m bars aggregated into completed 15m buckets; MACD histogram sign"),
    _derived_ready("pd_high_mod", "prior-session intraday high time", "prior session bond intraday bars"),
    _derived_ready("pd_low_mod", "prior-session intraday low time", "prior session bond intraday bars"),
    _derived("pd_late_selloff_streak", "consecutive prior-session late-selloff days", "full daily history using V1 _day_habits and _add_habits streak recurrence"),
    _derived_ready("pd_morning_high", "prior-day morning high state", "prior session intraday bars and V1 rule"),
    _derived("pd_pm_rebound_streak", "consecutive prior-session afternoon-rebound days", "full daily history using V1 _day_habits and _add_habits streak recurrence"),
    _derived("pd_path_sim", "correlation of prior two daily 15m close paths", "V1 _path_similarity on prior two sessions"),
    _derived("pd_rs", "prior-day bond return minus index return", "V1 _day_habits cross-asset relative-strength recurrence"),
    _derived("pd_support_ratio", "prior-day support-hold ratio during index declines", "aligned prior-day 15m bond/index OHLC series"),
    _context("idx_available", "whether required index data is available and trusted", "index feature snapshot health"),
    _context_ready("phase", "PRE/AT/POST phase from V1 15m node modulo 5m decision time", "completed 5m bar end timestamp; PRE remains execution-blocked without forming-15m data"),
    _context_ready("mod", "local exchange minute-of-day at completed 5m decision timestamp", "Asia/Shanghai bar-end timestamp"),
    _context_ready("node_mod", "V1 node-aligned minute-of-day", "V1 phase/node modulo convention"),
    _context_ready("idx_available", "index history availability after 35 completed 15m bars", "index completed 15m MACD warmup and bar count"),
    _context("unrealized_pnl_pct", "position unrealized PnL percent", "paper position ledger mark"),
]

# Explicit timeframe-qualified aliases for the native V2 multi-timeframe path.
# Each alias reads one independent completed-bar IndicatorSnapshot.
_MTF_INDICATOR_KEYS = (
    "macd_dif", "macd_dea", "macd_hist", "kdj_k", "kdj_d", "kdj_j",
    "rsi", "atr", "volume_sma", "volume_ratio", "change_pct",
    "ma5", "ma10", "ma20", "ema12", "ema26",
)
_MTF_DERIVED_FEATURE_KEYS = (
    "volume_ratio_same_slot", "support_price", "resistance_price",
    "support_distance_pct", "resistance_distance_pct",
    "support_touch_count", "resistance_touch_count", "risk_reward_to_resistance",
    "volume_profile_poc", "volume_area_high", "volume_area_low",
    "volume_node_above", "volume_node_below", "volume_profile_support",
    "volume_profile_resistance", "volume_profile_support_distance_pct",
    "volume_profile_resistance_distance_pct", "volume_profile_coverage",
)
_MTF_BAR_FEATURE_KEYS = ("open", "high", "low", "close", "volume")
for _timeframe in ("5m", "15m", "30m", "60m"):
    for _key in _MTF_BAR_FEATURE_KEYS:
        _specs.append(_direct(
            f"{_key}_{_timeframe}", "bond", _timeframe, _key,
            f"Bond {_timeframe} latest completed bar field: {_key}",
        ))
    for _key in (*_MTF_INDICATOR_KEYS, *_MTF_DERIVED_FEATURE_KEYS):
        _specs.append(_direct(
            f"{_key}_{_timeframe}", "bond", _timeframe, _key,
            f"Bond {_timeframe} completed-bar feature snapshot: {_key}",
        ))
    for _key in _MTF_INDICATOR_KEYS:
        _specs.append(_direct(
            f"prev_{_key}_{_timeframe}", "bond", _timeframe, f"prev_{_key}",
            f"Previous completed bond {_timeframe} bar indicator: {_key}",
        ))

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
    Non-direct features raise an error here; their dedicated builders must supply them.
    """
    aliases: list[FeatureAlias] = []
    for key in required_keys:
        spec = get_native_feature_spec(key)
        if spec.status != "direct":
            raise ValueError(f"native_feature_mapping_not_direct:{key}:{spec.status}")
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
        "derived": sum(row["status"] == "derived" for row in rows),
        "derived_pending": sum(row["status"] == "derived_pending" for row in rows),
        "context": sum(row["status"] == "context" for row in rows),
        "context_pending": sum(row["status"] == "context_pending" for row in rows),
        "features": rows,
    }
