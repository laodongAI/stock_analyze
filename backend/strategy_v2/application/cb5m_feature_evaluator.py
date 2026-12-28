"""Server-side CB5M feature evaluation over normalized, completed 5m bars.

This module deliberately refuses legacy market_tick timestamps. Callers must
supply an exchange-time contract produced by a trusted market-data adapter and
a server-side session/risk assessment. It never submits orders.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
from math import isfinite
from statistics import fmean
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from backend.strategy_v2.domain.cb5m_state_machine import (
    CB5MObservation, GateStatus, ObservationQuality,
)
from backend.domains.market.volume_provenance import validate_minute_volume_metadata
from backend.strategy_v2.application.cb5m_provider_contract import (
    TrustedCB5MBar, TrustedCB5MRiskSnapshot,
)

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_ALLOWED_SESSIONS = {"MORNING_SESSION", "AFTERNOON_SESSION"}
_REQUIRED_BAR_FIELDS = {
    "exchange_ts", "ingested_ts", "source_provider", "source_batch_id",
    "open", "high", "low", "close", "volume", "completed",
    "volume_source", "volume_unit", "volume_mode", "volume_period",
}


@dataclass(frozen=True, slots=True)
class CB5MFeatureResult:
    observation: CB5MObservation
    pool_tier: str
    freshness_status: str
    data_completeness: str
    blocked_reasons: tuple[str, ...]
    source_batch_id: str | None
    exchange_ts: datetime | None
    ingested_ts: datetime | None
    features: Mapping[str, float | str | bool | None]


def _timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError(f"{field}_must_be_iso8601_string")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field}_must_be_timezone_aware")
    if field in {"exchange_ts", "ingested_ts", "stock_exchange_ts"} and parsed.utcoffset().total_seconds() != 0:
        raise ValueError(f"{field}_must_be_utc")
    return parsed


def _number(row: Mapping[str, Any], field: str) -> float:
    value = row.get(field)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"bar_{field}_missing_or_non_numeric")
    result = float(value)
    if not isfinite(result) or result <= 0:
        raise ValueError(f"bar_{field}_invalid")
    return result


@dataclass(frozen=True, slots=True)
class _Noop:
    pass


def evaluate_cb5m_features(
    *,
    bond_bars: Sequence[Mapping[str, Any]],
    stock_bars: Sequence[Mapping[str, Any]],
    underlying_code: str | None,
    session_state: str,
    calendar_verified: bool,
    risk_assessment: Mapping[str, Any],
    now_utc: datetime,
    strategy_config: Any,
    pool_tier: str,
    premium_pct: float | None = None,
    st_or_delist_risk: bool | None = None,
    call_status: str | None = None,
    liquidity_gate: str | None = None,
    max_event_age_seconds: int = 420,
) -> CB5MFeatureResult:
    """Calculate one observation from server-loaded bars and trusted gate evidence.

    Bar mappings are newest-last and must carry source batch plus event/ingest
    time. risk_assessment must be constructed server-side, never copied from
    request JSON.
    """
    if pool_tier not in {"LINKAGE_CORE", "SPECULATIVE_GAMBLE"}:
        raise ValueError("invalid_pool_tier")
    if now_utc.tzinfo is None or now_utc.utcoffset() is None:
        raise ValueError("now_utc_must_be_timezone_aware")

    reasons: list[str] = []
    features: dict[str, float | str | bool | None] = {}
    if not calendar_verified:
        reasons.append("TRADING_CALENDAR_UNVERIFIED")
    if session_state not in _ALLOWED_SESSIONS:
        reasons.append("OUTSIDE_TRADING_SESSION")
    if not underlying_code:
        reasons.append("UNDERLYING_UNMAPPED")
    if len(bond_bars) < 24:
        reasons.append("BOND_5M_WINDOW_INCOMPLETE")

    if reasons:
        observation = CB5MObservation(
            bar_timestamp=now_utc, bar_index=0, completed=False,
            quality=ObservationQuality.UNKNOWN, risk_gate=GateStatus.UNKNOWN,
        )
        return CB5MFeatureResult(observation, pool_tier, "UNKNOWN", "UNKNOWN",
                                 tuple(reasons), None, None, None, features)

    try:
        bars = list(bond_bars[-24:])
        for bar in bars:
            missing = _REQUIRED_BAR_FIELDS.difference(bar)
            if missing:
                raise ValueError("BAR_FIELDS_MISSING:" + ",".join(sorted(missing)))
            if bar.get("completed") is not True:
                raise ValueError("BAR_INCOMPLETE")
            TrustedCB5MBar.from_mapping(bar)
            volume_contract = validate_minute_volume_metadata({
                "volume_source": bar.get("volume_source"),
                "volume_unit": bar.get("volume_unit"),
                "volume_mode": bar.get("volume_mode"),
                "volume_period": bar.get("volume_period"),
            }, "5")
            if not volume_contract.get("trusted"):
                raise ValueError("VOLUME_METADATA_UNVERIFIED:" + str(volume_contract.get("reason")))

        times = [_timestamp(row["exchange_ts"], "exchange_ts") for row in bars]
        ingested = [_timestamp(row["ingested_ts"], "ingested_ts") for row in bars]
        if any(b <= a for a, b in zip(times, times[1:])):
            raise ValueError("BOND_BAR_TIME_NOT_STRICTLY_INCREASING")
        if any(b < a for a, b in zip(ingested, ingested[1:])):
            raise ValueError("BOND_BAR_INGEST_TIME_OUT_OF_ORDER")
        if len({row["source_batch_id"] for row in bars}) != 1:
            raise ValueError("SOURCE_BATCH_MISMATCH")
        if len({row["source_provider"] for row in bars}) != 1:
            raise ValueError("SOURCE_PROVIDER_MISMATCH")
        if not all(str(row["source_provider"]).strip() and str(row["source_batch_id"]).strip() for row in bars):
            raise ValueError("SOURCE_PROVIDER_OR_BATCH_MISSING")

        last_bar, event_ts, ingest_ts = bars[-1], times[-1], ingested[-1]
        event_age = (now_utc.astimezone(ZoneInfo("UTC")) -
                     event_ts.astimezone(ZoneInfo("UTC"))).total_seconds()
        if event_age < -2:
            raise ValueError("FUTURE_EXCHANGE_TIMESTAMP")
        if event_age > max_event_age_seconds:
            raise ValueError("STALE_ALERT")
        ingest_lag = (ingest_ts - event_ts).total_seconds()
        if ingest_lag < 0:
            raise ValueError("INGEST_BEFORE_EXCHANGE_EVENT")
        if ingest_ts.astimezone(ZoneInfo("UTC")) > now_utc.astimezone(ZoneInfo("UTC")):
            raise ValueError("FUTURE_INGEST_TIMESTAMP")
        features["ingest_lag_seconds"] = ingest_lag
        features["bond_provider_contract_version"] = str(last_bar["provider_contract_version"])
        features["bond_provider_evidence_id"] = str(last_bar["provider_evidence_id"])
        if event_ts.astimezone(_SHANGHAI).date() != now_utc.astimezone(_SHANGHAI).date():
            raise ValueError("BAR_NOT_CURRENT_SESSION_DATE")

        def values(field: str) -> list[float]:
            return [_number(row, field) for row in bars]

        opens, highs, lows = values("open"), values("high"), values("low")
        closes, volumes = values("close"), values("volume")
        if any(h < max(o, c) or l > min(o, c) or h < l
               for o, h, l, c in zip(opens, highs, lows, closes)):
            raise ValueError("OHLC_INCONSISTENT")

        range_pct = (max(highs) - min(lows)) / min(lows)
        ma5, ma10, ma20 = fmean(closes[-5:]), fmean(closes[-10:]), fmean(closes[-20:])
        ma_spread = (max(ma5, ma10, ma20) - min(ma5, ma10, ma20)) / min(ma5, ma10, ma20)
        vol_ratio = fmean(volumes[-6:]) / fmean(volumes)
        prior_high = max(highs[:-1])
        breakout_volume_ratio = volumes[-1] / max(fmean(volumes[-7:-1]), 1e-12)
        features.update({
            "range_pct_24_5m": range_pct,
            "ma_spread_pct_5_10_20": ma_spread,
            "vol_ratio_6_24": vol_ratio,
            "breakout_volume_ratio_1_6": breakout_volume_ratio,
            "prev_platform_high_5m": prior_high,
            "breakout_bar_low_5m": lows[-1],
        })

        stock_by_ts = {}
        for row in stock_bars:
            if row.get("completed") is not True:
                continue
            for required in ("exchange_ts", "ingested_ts", "source_provider", "source_batch_id", "time_semantics", "open", "close"):
                if row.get(required) in (None, ""):
                    raise ValueError("UNDERLYING_BAR_CONTRACT_INCOMPLETE:" + required)
            TrustedCB5MBar.from_mapping({**row, "symbol": row.get("symbol") or underlying_code})
            stock_event_ts = _timestamp(row["exchange_ts"], "stock_exchange_ts")
            stock_ingested_ts = _timestamp(row["ingested_ts"], "ingested_ts")
            if stock_ingested_ts < stock_event_ts:
                raise ValueError("UNDERLYING_INGEST_BEFORE_EVENT")
            stock_by_ts[stock_event_ts] = row
        stock_bar = stock_by_ts.get(event_ts)
        if stock_bar is None:
            raise ValueError("UNDERLYING_5M_BAR_NOT_TIME_ALIGNED")
        if stock_bar.get("time_semantics") != "EXCHANGE_EVENT":
            raise ValueError("UNDERLYING_TIME_SEMANTICS_UNVERIFIED")
        stock_change = (_number(stock_bar, "close") /
                        _number(stock_bar, "open") - 1.0) * 100.0
        features["underlying_5m_change_pct"] = stock_change
        features["stock_provider_contract_version"] = str(stock_bar["provider_contract_version"])
        features["stock_provider_evidence_id"] = str(stock_bar["provider_evidence_id"])
        stock_confirm = stock_change > 0

        local_bar_time = event_ts.astimezone(_SHANGHAI).time()
        if time(11, 30) <= local_bar_time < time(13, 0):
            reasons.append("LUNCH_BREAK")
        if session_state == "MORNING_SESSION" and not (time(9, 30) <= local_bar_time <= time(11, 30)):
            reasons.append("SESSION_TIMESTAMP_MISMATCH")
        if session_state == "AFTERNOON_SESSION" and not (time(13, 0) <= local_bar_time <= time(15, 0)):
            reasons.append("SESSION_TIMESTAMP_MISMATCH")
        cutoff = time.fromisoformat(strategy_config.new_trigger_cutoff_local)
        if local_bar_time < time(9, 45) or local_bar_time > time(14, 30) or local_bar_time > cutoff:
            reasons.append("OUTSIDE_CB5M_TRIGGER_WINDOW")
        if st_or_delist_risk is None:
            reasons.append("ST_DELIST_RISK_UNKNOWN")
        elif st_or_delist_risk:
            reasons.append("ST_DELIST_RISK")
        if call_status is None:
            reasons.append("CALL_STATUS_UNKNOWN")
        elif call_status in {"ANNOUNCED_CALL", "CALL_NEAR_THRESHOLD", "SUSPENDED"}:
            reasons.append("CALL_RISK")
        if liquidity_gate is None:
            reasons.append("LIQUIDITY_GATE_UNKNOWN")
        elif liquidity_gate != "PASS":
            reasons.append("LIQUIDITY_BLOCKED")
        if premium_pct is None:
            reasons.append("PREMIUM_UNKNOWN")
        elif pool_tier == "LINKAGE_CORE" and premium_pct > 30:
            reasons.append("PREMIUM_OUTSIDE_CORE_POOL")

        risk_gate = GateStatus.UNKNOWN
        try:
            risk_snapshot = TrustedCB5MRiskSnapshot.from_mapping(risk_assessment)
            risk_age = (now_utc.astimezone(ZoneInfo("UTC")) - risk_snapshot.as_of_exchange_ts).total_seconds()
            if risk_age < -2 or risk_age > max_event_age_seconds:
                raise ValueError("RISK_SNAPSHOT_STALE_OR_FUTURE")
            if risk_snapshot.as_of_exchange_ts > event_ts:
                raise ValueError("RISK_SNAPSHOT_AFTER_BAR_AS_OF")
            features["risk_assessment_id"] = risk_snapshot.assessment_id
            features["risk_provider_contract_version"] = risk_snapshot.provider_contract_version
            features["risk_provider_evidence_id"] = risk_snapshot.provider_evidence_id
            features["risk_source_evidence_ids"] = "|".join(risk_snapshot.source_evidence_ids)
            gate_status = risk_snapshot.status
            if gate_status != "PASS":
                reasons.append("SERVER_RISK_GATE_" + str(gate_status or "UNKNOWN"))
            if not str(risk_assessment.get("assessment_id") or "").strip():
                reasons.append("RISK_ASSESSMENT_ID_MISSING")
            risk_gate = GateStatus.PASS if not reasons else GateStatus.BLOCKED
        except (KeyError, TypeError, ValueError) as exc:
            reasons.append("RISK_SNAPSHOT_UNVERIFIED:" + (str(exc) or "INVALID"))
            explicit_hard_blocks = {
                "ST_DELIST_RISK", "CALL_RISK", "LIQUIDITY_BLOCKED",
                "PREMIUM_OUTSIDE_CORE_POOL",
            }
            risk_gate = (
                GateStatus.BLOCKED
                if explicit_hard_blocks.intersection(reasons)
                else GateStatus.UNKNOWN
            )

        config = strategy_config
        accumulation = (
            range_pct <= config.accumulation_max_range_pct
            and ma_spread <= config.ma_compression_max_pct
            and vol_ratio <= config.volume_contraction_max_ratio
        )
        breakout = (
            closes[-1] > prior_high
            and breakout_volume_ratio >= config.breakout_volume_min_ratio
        )
        observation = CB5MObservation(
            bar_timestamp=event_ts, bar_index=int(event_ts.timestamp() // 300),
            completed=True, quality=ObservationQuality.VALID,
            accumulation=accumulation, breakout=breakout,
            stock_confirm=stock_confirm, continuation=closes[-1] >= prior_high,
            retest_confirm=(lows[-1] <= prior_high * (1 + config.pullback_tolerance_pct)
                            and closes[-1] >= prior_high),
            invalidated=False, risk_gate=risk_gate,
            close=closes[-1], high=highs[-1], low=lows[-1],
            platform_high=prior_high, platform_low=min(lows[:-1]),
            invalidation_price=min(lows[:-1]),
        )
        return CB5MFeatureResult(
            observation, pool_tier, "FRESH", "FULL" if not reasons else "PARTIAL",
            tuple(reasons), str(last_bar["source_batch_id"]), event_ts, ingest_ts, features,
        )
    except (KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
        reason = str(exc) or "FEATURE_INPUT_INVALID"
        quality = (ObservationQuality.BLOCKED
                   if reason in {"STALE_ALERT", "FUTURE_EXCHANGE_TIMESTAMP", "BAR_INCOMPLETE"}
                   else ObservationQuality.UNKNOWN)
        observation = CB5MObservation(
            bar_timestamp=now_utc, bar_index=0, completed=False,
            quality=quality, risk_gate=GateStatus.UNKNOWN,
        )
        freshness = "STALE_ALERT" if reason == "STALE_ALERT" else "UNKNOWN"
        return CB5MFeatureResult(observation, pool_tier, freshness, "UNKNOWN",
                                 (reason,), None, None, None, features)


__all__ = ["CB5MFeatureResult", "evaluate_cb5m_features"]
