"""Semantic FeatureSpec contracts for existing V2 indicator calculations."""
from __future__ import annotations
from dataclasses import dataclass, replace
from typing import Optional


@dataclass(frozen=True, slots=True)
class FeatureSpec:
    feature_id: str
    semantic_version: str
    asset_scope: tuple[str, ...]
    input_fields: tuple[str, ...]
    input_timeframes: tuple[str, ...]
    formula: str
    parameters: tuple[tuple[str, int | float | str], ...]
    unit: str
    warmup_bars: int
    window_semantics: str
    missing_policy: str
    requires_completed_bar: bool = True
    output_type: str = "number"
    value_range: Optional[tuple[float, float]] = None
    required_metadata: tuple[str, ...] = ()
    implementation_version: str = "v2-indicators-2"
    golden_vector_id: str | None = None
    golden_vector_status: str = "pending"
    unit_semantics: str = ""
    allowed_values: tuple[str, ...] = ()
    warmup_required: bool = True

    def __post_init__(self) -> None:
        if not self.feature_id.strip() or not self.semantic_version.strip():
            raise ValueError("feature_id and semantic_version are required")
        if not self.asset_scope or any(a not in {"bond", "stock", "index", "sector"} for a in self.asset_scope):
            raise ValueError(f"invalid asset scope: {self.feature_id}")
        if not self.input_fields or not self.input_timeframes:
            raise ValueError(f"feature inputs are required: {self.feature_id}")
        if not self.formula.strip() or not self.window_semantics.strip():
            raise ValueError(f"formula and window semantics are required: {self.feature_id}")
        if type(self.warmup_bars) is not int or self.warmup_bars < 0:
            raise ValueError(f"warmup_bars must be a non-negative integer: {self.feature_id}")
        if type(self.warmup_required) is not bool:
            raise ValueError(f"warmup_required must be boolean: {self.feature_id}")
        if self.warmup_required and self.warmup_bars < 1:
            raise ValueError(f"computed feature requires positive warmup_bars: {self.feature_id}")
        if not self.warmup_required and self.warmup_bars != 0:
            raise ValueError(f"source-field feature must use zero warmup_bars: {self.feature_id}")
        if self.output_type not in {"number", "boolean", "string"}:
            raise ValueError(f"unsupported output type: {self.feature_id}")
        if self.output_type != "number" and self.value_range is not None:
            raise ValueError(f"value_range only applies to numeric features: {self.feature_id}")
        if self.output_type == "string" and not self.allowed_values:
            raise ValueError(f"string features require allowed_values: {self.feature_id}")
        if self.output_type != "string" and self.allowed_values:
            raise ValueError(f"allowed_values only applies to string features: {self.feature_id}")
        if self.value_range is not None and self.value_range[0] > self.value_range[1]:
            raise ValueError(f"invalid value range: {self.feature_id}")
        if self.golden_vector_status not in {"pending", "verified"}:
            raise ValueError(f"invalid golden vector status: {self.feature_id}")
        if self.golden_vector_status == "verified" and not self.golden_vector_id:
            raise ValueError(f"verified golden vector requires an id: {self.feature_id}")
        if not self.unit_semantics:
            semantics = {
                "price": "inherits the source asset quote unit (bond CNY per 100 face value; stock CNY per share; index points)",
                "index": "indicator points on a 0-100 scale unless this feature explicitly has an unbounded range",
                "volume": "手 per bar",
                "ratio": "dimensionless decimal ratio; 0.01 represents 1%",
            }.get(self.unit, self.unit)
            if self.feature_id == "kdj_j":
                semantics = "indicator points; J is unbounded and may be below 0 or above 100"
            object.__setattr__(self, "unit_semantics", semantics)
        if self.missing_policy not in {"invalid", "unknown", "unknown_if_untrusted"}:
            raise ValueError(f"invalid missing policy: {self.feature_id}")


def build_indicator_feature_specs(
    *, macd_fast=12, macd_slow=26, macd_signal=9, kdj_period=9,
    rsi_period=14, atr_period=14, volume_period=20, relative_period=1,
) -> tuple[FeatureSpec, ...]:
    """Build specs matching the current IndicatorService parameterization."""
    if min(macd_fast, macd_slow, macd_signal, kdj_period, rsi_period,
           atr_period, volume_period, relative_period) < 1 or macd_fast >= macd_slow:
        raise ValueError("invalid indicator feature parameters")
    tf=("request.timeframe",)
    assets=("bond", "stock", "index", "sector")
    out=[
      FeatureSpec("macd_dif","1.0.0",assets,("close",),tf,
        "EMA(close, fast, adjust=False) - EMA(close, slow, adjust=False)",
        (("fast",macd_fast),("slow",macd_slow)),"price",macd_slow+macd_signal,
        "Recursive EMA seeded from first close; numeric values emit from first close; V2 snapshot-wide readiness requires slow+signal bars.","invalid"),
      FeatureSpec("macd_dea","1.0.0",assets,("close",),tf,
        "EMA(DIF, signal, adjust=False)",
        (("fast",macd_fast),("slow",macd_slow),("signal",macd_signal)),"price",macd_slow+macd_signal,
        "Recursive EMA over DIF; readiness requires slow+signal bars.","invalid"),
      FeatureSpec("macd_hist","1.0.0",assets,("close",),tf,
        "2 * (DIF - DEA)",
        (("fast",macd_fast),("slow",macd_slow),("signal",macd_signal)),"price",macd_slow+macd_signal,
        "Same-bar DIF minus DEA multiplied by two; readiness requires slow+signal bars.","invalid"),
      FeatureSpec("kdj_k","1.0.0",assets,("high","low","close"),tf,
        "EMA(RSV(period), span=5, adjust=False)",
        (("period",kdj_period),("k_smoothing_span",5),("d_smoothing_span",5)),"index",kdj_period,
        "RSV uses current bar plus prior period-1 bars; K uses recursive EMA span 5.","invalid",value_range=(0,100)),
      FeatureSpec("kdj_d","1.0.0",assets,("high","low","close"),tf,
        "EMA(K, span=5, adjust=False)",
        (("period",kdj_period),("k_smoothing_span",5),("d_smoothing_span",5)),"index",kdj_period,
        "D is recursive EMA span 5 over K; initialization begins from first RSV.","invalid",value_range=(0,100)),
      FeatureSpec("kdj_j","1.0.0",assets,("high","low","close"),tf,
        "3 * K - 2 * D",
        (("period",kdj_period),("k_smoothing_span",5),("d_smoothing_span",5)),"index",kdj_period,
        "Same-bar K and D; J is not clamped and may fall below 0 or exceed 100.","invalid"),
      FeatureSpec("rsi","1.0.0",assets,("close",),tf,
        "100 - 100/(1 + EMA(gain,2p-1)/EMA(loss,2p-1)); zero loss => 50",
        (("period",rsi_period),("ema_span",2*rsi_period-1)),"index",rsi_period+1,
        "Close deltas; Wilder-equivalent alpha=1/p; first close has no delta.","invalid",value_range=(0,100)),
      FeatureSpec("atr","1.0.0",assets,("high","low","close"),tf,
        "SMA(TrueRange, period, min_periods=1)",(("period",atr_period),),"price",atr_period,
        "TrueRange includes high-low and prior-close gaps; trailing window includes current bar; partial window emits.","invalid"),
      FeatureSpec("volume_sma","1.0.0",assets,("volume",),tf,
        "SMA(volume, period, min_periods=1)",(("period",volume_period),),"volume",volume_period,
        "Trailing N bars including current bar; output gated by trusted volume provenance (source allowlist: eastmoney_push2his, akshare_eastmoney_cov_min, sina_kline; unit=手; mode=per_bar; period must match request timeframe).","unknown_if_untrusted",
        required_metadata=("source","unit=手","mode=per_bar","period")),
      FeatureSpec("volume_ratio","1.0.0",assets,("volume",),tf,
        "volume / SMA(volume, period, min_periods=1)",(("period",volume_period),),"ratio",volume_period,
        "Current volume divided by trailing mean including current bar; source must be eastmoney_push2his, akshare_eastmoney_cov_min or sina_kline; unit=手; mode=per_bar; period must match request timeframe.",
        "unknown_if_untrusted",required_metadata=("source","unit=手","mode=per_bar","period")),
      FeatureSpec("change_pct","1.0.0",assets,("close",),tf,
        "close[t] / close[t-1] - 1",(),"ratio",2,
        "One-bar close-to-close simple return; first observation invalid; decimal ratio, not percent points.","invalid"),
    ]
    for p in (5,10,20):
        out.append(FeatureSpec(f"ma{p}","1.0.0",assets,("close",),tf,
          f"SMA(close,{p},min_periods=1)",(("period",p),),"price",p,
          "Trailing N closes including current bar; partial windows emit; warmup gates readiness.","invalid"))
    for p in (12,26):
        out.append(FeatureSpec(f"ema{p}","1.0.0",assets,("close",),tf,
          f"EMA(close,span={p},adjust=False)",(("period",p),),"price",p,
          "Recursive adjust=False EMA seeded from first close; warmup gates readiness.","invalid"))
    out.append(FeatureSpec("stock_bond_relative_strength","1.0.0",("bond","stock"),
      ("bond.close","stock.close"),tf,"bond_return_N - stock_return_N",
      (("period",relative_period),),"ratio",relative_period+1,
      "Exact timestamp matches only; endpoints N bond bars apart; no forward-fill; missing intermediate stock bars invalidate endpoint.",
      "unknown"))
    return tuple(replace(spec, golden_vector_id="indicator-core-ohlcv-v1") for spec in out)



def build_point_in_time_bond_feature_specs() -> tuple[FeatureSpec, ...]:
    """Contracts for point-in-time bond profile and quote-derived numeric features."""
    periods = ("1m", "5m", "15m", "30m", "60m", "1d", "daily")
    return (
        FeatureSpec(
            "days_to_maturity_calendar", "1.0.0", ("bond",),
            ("bond_profile_history.expire_date", "decision.as_of"),
            periods,
            "(expire_date - exchange_local_as_of_date).days",
            (), "calendar_day", 1,
            "Signed natural-calendar-day difference between the historical profile expiry date and the exchange-local as_of date; expiry date is selected only from profile rows observed at or before as_of.",
            "unknown", requires_completed_bar=False,
            unit_semantics="calendar days; zero means the exchange-local as_of date is the maturity date; negative values indicate a past maturity date.",
            golden_vector_id="bond-maturity-calendar-synthetic-v1",
        ),
        FeatureSpec(
            "bid_ask_spread_bps", "1.0.0", ("bond",),
            ("market_tick.best_bid", "market_tick.best_ask", "market_tick.ts"),
            periods,
            "(best_ask - best_bid) / ((best_ask + best_bid) / 2) * 10000",
            (), "bps", 1,
            "Same historical market_tick quote snapshot only; both sides must be positive and best_ask must be greater than or equal to best_bid; freshness is independently gated by max_tick_age_seconds.",
            "unknown", requires_completed_bar=False,
            unit_semantics="basis points of the bid/ask midpoint; 1 bps = 0.01%.",
            golden_vector_id="bond-bid-ask-spread-synthetic-v1",
        ),
        FeatureSpec(
            "double_low", "1.0.0", ("bond",),
            ("market_tick.price", "market_tick.premium"),
            periods, "bond_price + premium_rate_percentage_points",
            (), "bond_price_plus_premium_points", 1,
            "Price per 100 face value plus conversion premium in percentage points; both values come from the same historical tick snapshot, with no implicit scaling.",
            "unknown", requires_completed_bar=False,
            unit_semantics="screening score: bond price points plus premium percentage points; not a currency amount.",
            golden_vector_id="bond-double-low-synthetic-v1",
        ),
        FeatureSpec(
            "conversion_value", "1.0.0", ("bond",),
            ("market_tick.convert_value", "market_tick.ts"),
            periods, "historical_market_tick.convert_value",
            (), "CNY_per_100_face", 1,
            "Historical conversion value per 100 face value from the same point-in-time market_tick; source computes 100 / conversion_price * underlying_stock_price.",
            "unknown", requires_completed_bar=False,
            unit_semantics="CNY per 100 CNY face value, selected from the historical tick observed no later than as_of.",
            golden_vector_id="bond-conversion-value-synthetic-v1",
        ),
        FeatureSpec(
            "redeem_days_to_last_trade_calendar", "1.0.0", ("bond",),
            ("bond_profile_event_history.last_trade_date", "bond_profile_event_history.observed_at", "decision.as_of"),
            periods, "(last_trade_date - exchange_local_as_of_date).days",
            (), "calendar_day", 1,
            "Signed natural-day difference to the latest as-of-observed redemption event last-trade date.",
            "unknown", requires_completed_bar=False,
            golden_vector_id="bond-redeem-last-trade-calendar-synthetic-v1",
        ),
        FeatureSpec(
            "redeem_days_to_redemption_calendar", "1.0.0", ("bond",),
            ("bond_profile_event_history.redemption_date", "bond_profile_event_history.observed_at", "decision.as_of"),
            periods, "(redemption_date - exchange_local_as_of_date).days",
            (), "calendar_day", 1,
            "Signed natural-day difference to the latest as-of-observed redemption execution end date.",
            "unknown", requires_completed_bar=False,
            golden_vector_id="bond-redeem-date-calendar-synthetic-v1",
        ),
        FeatureSpec(
            "redeem_days_to_last_trade_trading", "1.0.0", ("bond",),
            ("bond_profile_event_history.last_trade_date", "exchange_trading_calendar", "decision.as_of"),
            periods, "signed_count(exchange_trading_days(as_of_date, last_trade_date))",
            (), "trading_day", 1,
            "Signed count of exchange sessions strictly after as_of date through target date; UNKNOWN without an injected complete exchange calendar.",
            "unknown", requires_completed_bar=False,
            required_metadata=("trading_calendar_version",),
            golden_vector_id="bond-redeem-last-trade-trading-synthetic-v1",
        ),
        FeatureSpec(
            "redeem_days_to_redemption_trading", "1.0.0", ("bond",),
            ("bond_profile_event_history.redemption_date", "exchange_trading_calendar", "decision.as_of"),
            periods, "signed_count(exchange_trading_days(as_of_date, redemption_date))",
            (), "trading_day", 1,
            "Signed count of exchange sessions strictly after as_of date through target date; UNKNOWN without an injected complete exchange calendar.",
            "unknown", requires_completed_bar=False,
            required_metadata=("trading_calendar_version",),
            golden_vector_id="bond-redeem-date-trading-synthetic-v1",
        ),
        FeatureSpec(
            "is_resale_active", "1.0.0", ("bond",),
            ("bond_profile_event_history.event_type", "bond_profile_event_history.event_status",
             "bond_profile_event_history.observed_at", "decision.as_of"),
            periods,
            "event_type in (put,resale,sellback) and event_status in "
            "(sellback_active,resale_active,回售中,实施回售)",
            (), "boolean", 1,
            "TRUE only for explicit active put/resale statuses; UNKNOWN for absent or unrecognized statuses until the source status taxonomy is verified.",
            "unknown", requires_completed_bar=False, output_type="boolean",
            unit_semantics="three-valued boolean: TRUE for explicit active statuses; otherwise UNKNOWN until inactive status semantics are standardized.",
            golden_vector_id="bond-resale-active-synthetic-v1",
        ),
        FeatureSpec(
            "redeem_event_stage", "1.0.0", ("bond",),
            ("bond_profile_event_history.event_type", "bond_profile_event_history.event_status",
             "bond_profile_event_history.announced_date", "bond_profile_event_history.effective_date",
             "bond_profile_event_history.last_trade_date", "bond_profile_event_history.redemption_date",
             "bond_profile_event_history.observed_at", "decision.as_of"),
            periods,
            "point_in_time_redemption_event_stage(event_status,event_dates,as_of)",
            (), "event_stage", 1,
            "Lifecycle phase of the latest as-of-observed redemption event.",
            "unknown", requires_completed_bar=False, output_type="string",
            unit_semantics="categorical event phase; not a numeric score.",
            allowed_values=("unknown", "not_triggered", "announced", "processing",
                            "triggered", "execution_window", "last_trade_passed",
                            "completed", "cancelled"),
            golden_vector_id="bond-redeem-event-stage-synthetic-v1",
        ),
        FeatureSpec(
            "resale_event_stage", "1.0.0", ("bond",),
            ("bond_profile_event_history.event_type", "bond_profile_event_history.event_status",
             "bond_profile_event_history.observed_at", "decision.as_of"),
            periods,
            "point_in_time_resale_event_stage(event_type,event_status,as_of)",
            (), "event_stage", 1,
            "Lifecycle phase of the latest as-of-observed put/resale event.",
            "unknown", requires_completed_bar=False, output_type="string",
            unit_semantics="categorical resale phase; not a numeric score.",
            allowed_values=("unknown", "active"),
            golden_vector_id="bond-resale-event-stage-synthetic-v1",
        ),
    )


def build_multi_timeframe_indicator_feature_specs(
    timeframes: tuple[str, ...] = ("5m", "15m", "30m", "60m"),
) -> tuple[FeatureSpec, ...]:
    """Return explicit, independently calculated indicator contracts per timeframe.

    Suffixed feature IDs bind to exactly one source timeframe. The runtime
    assembler must populate each alias from that timeframe's own snapshot.
    """
    supported = {"5m", "15m", "30m", "60m"}
    if not timeframes or len(set(timeframes)) != len(timeframes) or set(timeframes) - supported:
        raise ValueError("unsupported_multi_timeframe_feature_timeframes")
    output: list[FeatureSpec] = []
    for timeframe in timeframes:
        for raw_key in ("open", "high", "low", "close", "volume"):
            output.append(FeatureSpec(
                feature_id=f"{raw_key}_{timeframe}",
                semantic_version="1.0.0",
                asset_scope=("bond",),
                input_fields=(raw_key, "bar_timestamp"),
                input_timeframes=(timeframe,),
                formula=f"latest completed {timeframe} bar {raw_key}",
                parameters=(),
                unit="volume" if raw_key == "volume" else "price",
                warmup_bars=0,
                warmup_required=False,
                window_semantics="Latest completed source-timeframe OHLCV bar; never read a forming bar.",
                missing_policy="unknown",
                implementation_version="v2-mtf-bar-fields-1",
                unit_semantics="per-bar volume in provider-declared hand unit" if raw_key == "volume" else "source asset quoted price",
            ))
        for spec in build_indicator_feature_specs():
            output.append(replace(
                spec,
                feature_id=f"{spec.feature_id}_{timeframe}",
                input_timeframes=(timeframe,),
                formula=f"{spec.formula} [source_timeframe={timeframe}]",
                window_semantics=f"{spec.window_semantics} Source bars are independently sampled at {timeframe}.",
                implementation_version="v2-mtf-indicators-1",
            ))
        for feature_id, unit, formula in (
            ("support_price", "price", "nearest confirmed local pivot low at or below current close"),
            ("resistance_price", "price", "nearest confirmed local pivot high above current close"),
            ("support_distance_pct", "ratio", "(current_close - support_price) / current_close"),
            ("resistance_distance_pct", "ratio", "(resistance_price - current_close) / current_close"),
            ("support_touch_count", "count", "distinct prior sessions with completed bars intersecting support tolerance"),
            ("resistance_touch_count", "count", "distinct prior sessions with completed bars intersecting resistance tolerance"),
            ("risk_reward_to_resistance", "ratio", "resistance_distance_pct / support_distance_pct"),
        ):
            output.append(FeatureSpec(
                feature_id=f"{feature_id}_{timeframe}",
                semantic_version="1.0.0",
                asset_scope=("bond",),
                input_fields=("high", "low", "close", "bar_timestamp"),
                input_timeframes=(timeframe,),
                formula=formula,
                parameters=(("left_bars", 3), ("right_bars", 2), ("touch_tolerance_pct", 0.003)),
                unit=unit,
                warmup_bars=6,
                window_semantics=(
                    f"Only local pivots with three completed bars on the left and "
                    f"two completed bars on the right are eligible on {timeframe}; "
                    "the right-side confirmation bar must be completed by decision as_of. "
                    "Nearest support/resistance is selected relative to current completed close."
                ),
                missing_policy="unknown",
                implementation_version="v2-mtf-swing-structure-1",
                unit_semantics=(
                    "source asset price" if unit == "price" else
                    "count of distinct exchange-local sessions" if unit == "count" else
                    "dimensionless reward-to-risk multiple" if feature_id == "risk_reward_to_resistance" else
                    "dimensionless volume multiple; 1.0 equals the reference-volume baseline"
                    if feature_id in {"volume_ratio", "volume_ratio_same_slot"} else
                    "dimensionless decimal fraction; 0.01 represents 1%"
                ),
            ))
        for feature_id, unit, formula in (
            ("volume_profile_poc", "price", "price bin with the highest HLC3-assigned completed-bar volume"),
            ("volume_area_high", "price", "upper boundary of contiguous 70% completed-bar volume area"),
            ("volume_area_low", "price", "lower boundary of contiguous 70% completed-bar volume area"),
            ("volume_node_above", "price", "highest-volume price bin above latest completed close"),
            ("volume_node_below", "price", "highest-volume price bin below latest completed close"),
            ("volume_profile_support", "price", "nearest volume-area/node support below latest completed close"),
            ("volume_profile_resistance", "price", "nearest volume-area/node resistance above latest completed close"),
            ("volume_profile_support_distance_pct", "ratio", "(close - volume_profile_support) / close"),
            ("volume_profile_resistance_distance_pct", "ratio", "(volume_profile_resistance - close) / close"),
            ("volume_profile_coverage", "ratio", "valid positive-volume completed bars / profile lookback bars"),
        ):
            output.append(FeatureSpec(
                feature_id=f"{feature_id}_{timeframe}",
                semantic_version="1.0.0",
                asset_scope=("bond",),
                input_fields=("high", "low", "close", "volume", "bar_timestamp"),
                input_timeframes=(timeframe,),
                formula=formula,
                parameters=(("lookback_bars", 120), ("value_area_ratio", 0.70), ("bin_width_ratio", 0.001)),
                unit=unit,
                warmup_bars=20,
                window_semantics=(
                    "Completed OHLCV bars only. Per-bar volume is assigned to HLC3 typical-price bins; "
                    "this is an explicit bar-volume proxy, not tick-level volume-at-price. "
                    "Only trusted per-bar volume in hands is accepted."
                ),
                missing_policy="unknown_if_untrusted",
                required_metadata=("volume_source", "volume_unit=手", "volume_mode=per_bar", "volume_period"),
                implementation_version="v2-mtf-volume-profile-proxy-1",
                unit_semantics=(
                    "source asset quoted price" if unit == "price" else
                    "dimensionless fraction; coverage is valid bars divided by lookback bars"
                ),
            ))
        output.append(FeatureSpec(
            feature_id=f"volume_ratio_same_slot_{timeframe}",
            semantic_version="1.0.0",
            asset_scope=("bond",),
            input_fields=("volume", "bar_timestamp"),
            input_timeframes=(timeframe,),
            formula="current_completed_bar.volume / median(previous_session_volumes_at_same_exchange_local_HHMM)",
            parameters=(("lookback_sessions", 10), ("min_observations", 3)),
            unit="ratio",
            warmup_bars=3,
            window_semantics=(
                f"Compare the current completed {timeframe} bar only with prior-session "
                "bars having the same Asia/Shanghai HH:MM end slot; current session "
                "and future bars are excluded; median of up to 10 prior sessions."
            ),
            missing_policy="unknown_if_untrusted",
            required_metadata=("volume_source", "volume_unit=手", "volume_mode=per_bar", "volume_period"),
            implementation_version="v2-mtf-volume-slot-1",
            unit_semantics="dimensionless ratio; 2.0 means twice the historical same-slot median volume.",
        ))
    return tuple(output)


def build_all_feature_specs() -> tuple[FeatureSpec, ...]:
    """Return generic, multi-timeframe and point-in-time bond specs."""
    return (
        *build_indicator_feature_specs(),
        *build_multi_timeframe_indicator_feature_specs(),
        *build_point_in_time_bond_feature_specs(),
    )


__all__ = [
    "FeatureSpec", "build_indicator_feature_specs",
    "build_multi_timeframe_indicator_feature_specs",
    "build_point_in_time_bond_feature_specs", "build_all_feature_specs",
]
