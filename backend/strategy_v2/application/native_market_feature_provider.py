"""Build native V2 feature snapshots from the read-only V1 market-data adapter."""
from __future__ import annotations

from datetime import datetime, timedelta
from hashlib import sha256
import json
import math
from statistics import median
from zoneinfo import ZoneInfo
from typing import Mapping, Sequence

from backend.strategy_v2.application.cross_asset_alignment import (
    AlignedAssetSet, AlignedMultiTimeframeAssetSet, CrossAssetAlignmentPolicy,
    align_cross_asset_snapshots, align_cross_asset_multi_timeframe_snapshots,
)
from backend.strategy_v2.application.multi_timeframe_features import (
    FeatureSnapshot,
    SUPPORTED_TIMEFRAMES,
    elapsed_market_age,
)
from backend.strategy_v2.indicators import IndicatorService


EXCHANGE_TZ = ZoneInfo("Asia/Shanghai")


def _v1_session_filtered_request(request):
    if request.timeframe != "5m":
        return request
    kept = []
    for bar in request.bars:
        local = bar.timestamp.astimezone(EXCHANGE_TZ)
        end_mod = local.hour * 60 + local.minute
        start_mod = end_mod - 5
        in_session = ((570 <= start_mod and end_mod <= 690)
                      or (780 <= start_mod and end_mod <= 900))
        if in_session:
            kept.append(bar)
    if not kept:
        raise ValueError(f"native_feature_no_v1_session_bars:{request.symbol}:5m")
    revision_payload = [
        [bar.timestamp.isoformat(), bar.open, bar.high, bar.low, bar.close, bar.volume]
        for bar in kept
    ]
    revision = sha256(json.dumps(
        [request.source_revision, revision_payload], separators=(",", ":"), allow_nan=False
    ).encode()).hexdigest()
    return type(request)(
        symbol=request.symbol, market=request.market, timeframe=request.timeframe,
        bars=tuple(kept), as_of=request.as_of, source=request.source,
        source_revision=revision, price_basis=request.price_basis,
        include_unclosed_tail=request.include_unclosed_tail,
        volume_metadata=request.volume_metadata,
    )




def _confirmed_swing_structure(
    bars,
    *,
    left_bars: int = 3,
    right_bars: int = 2,
    touch_tolerance_pct: float = 0.003,
):
    """Find nearest confirmed pivot support/resistance without right-side look-ahead."""
    empty = {
        "support_price": None, "resistance_price": None,
        "support_distance_pct": None, "resistance_distance_pct": None,
        "support_touch_count": None, "resistance_touch_count": None,
        "risk_reward_to_resistance": None,
    }
    rows = tuple(bars)
    if len(rows) < left_bars + right_bars + 1:
        return empty, {"warmup_complete": False, "support": None, "resistance": None}
    latest_index = len(rows) - 1
    current_close = float(rows[-1].close)
    support_pivots = []
    resistance_pivots = []
    for index in range(left_bars, latest_index - right_bars + 1):
        confirmation_index = index + right_bars
        pivot = rows[index]
        left = rows[index - left_bars:index]
        right = rows[index + 1:index + right_bars + 1]
        if pivot.low < min(bar.low for bar in left) and pivot.low <= min(bar.low for bar in right):
            support_pivots.append((float(pivot.low), pivot.timestamp, rows[confirmation_index].timestamp))
        if pivot.high > max(bar.high for bar in left) and pivot.high >= max(bar.high for bar in right):
            resistance_pivots.append((float(pivot.high), pivot.timestamp, rows[confirmation_index].timestamp))

    supports = [item for item in support_pivots if item[0] <= current_close]
    resistances = [item for item in resistance_pivots if item[0] > current_close]
    support = max(supports, key=lambda item: (item[0], item[2])) if supports else None
    resistance = min(resistances, key=lambda item: (item[0], -item[2].timestamp())) if resistances else None

    def touches(level):
        if level is None:
            return None
        price = level[0]
        touched_days = set()
        for bar in rows:
            local = bar.timestamp.astimezone(EXCHANGE_TZ)
            intersects = (
                bar.low <= price * (1 + touch_tolerance_pct)
                and bar.high >= price * (1 - touch_tolerance_pct)
            )
            if intersects:
                touched_days.add(local.date())
        return len(touched_days)

    support_distance = (
        (current_close - support[0]) / current_close if support else None
    )
    resistance_distance = (
        (resistance[0] - current_close) / current_close if resistance else None
    )
    risk_reward = (
        resistance_distance / support_distance
        if resistance_distance is not None and support_distance is not None and support_distance > 0
        else None
    )
    values = {
        "support_price": support[0] if support else None,
        "resistance_price": resistance[0] if resistance else None,
        "support_distance_pct": support_distance,
        "resistance_distance_pct": resistance_distance,
        "support_touch_count": touches(support),
        "resistance_touch_count": touches(resistance),
        "risk_reward_to_resistance": risk_reward,
    }
    evidence = {
        "warmup_complete": True,
        "support": None if support is None else {
            "level_timestamp": support[1].isoformat(),
            "confirmed_at": support[2].isoformat(),
        },
        "resistance": None if resistance is None else {
            "level_timestamp": resistance[1].isoformat(),
            "confirmed_at": resistance[2].isoformat(),
        },
    }
    return values, evidence


def _bar_volume_profile(
    bars,
    timeframe: str,
    volume_metadata: Mapping[str, str],
    *,
    lookback_bars: int = 120,
    value_area_ratio: float = 0.70,
):
    """Approximate volume-at-price from completed OHLCV bars.

    Each bar's volume is assigned to its HLC3 typical-price bin. This is a
    bar-level proxy, not tick-level traded volume distribution; provenance
    explicitly records the approximation and source-volume trust contract.
    """
    keys = (
        "volume_profile_poc", "volume_area_high", "volume_area_low",
        "volume_node_above", "volume_node_below", "volume_profile_support",
        "volume_profile_resistance", "volume_profile_support_distance_pct",
        "volume_profile_resistance_distance_pct", "volume_profile_coverage",
    )
    empty = {key: None for key in keys}
    metadata = dict(volume_metadata or {})
    expected_period = timeframe.removesuffix("m")
    trusted = (
        timeframe in {"5m", "15m", "30m", "60m"}
        and metadata.get("source") in {"eastmoney_push2his", "akshare_eastmoney_cov_min", "sina_kline"}
        and metadata.get("unit") == "手"
        and metadata.get("mode") == "per_bar"
        and str(metadata.get("period") or "") == expected_period
    )
    rows = tuple(bars)[-lookback_bars:]
    if not trusted or len(rows) < 20:
        return empty, {
            "warmup_complete": False, "trusted_volume": trusted,
            "bar_count": len(rows), "method": "completed_bar_hlc3_volume_proxy",
        }
    close = float(rows[-1].close)
    bin_size = max(0.01, close * 0.001)
    histogram: dict[int, float] = {}
    total_volume = 0.0
    valid_bars = 0
    for bar in rows:
        volume = float(bar.volume)
        typical = (float(bar.high) + float(bar.low) + float(bar.close)) / 3.0
        if not all(math.isfinite(value) for value in (volume, typical)) or volume <= 0:
            continue
        index = int(round(typical / bin_size))
        histogram[index] = histogram.get(index, 0.0) + volume
        total_volume += volume
        valid_bars += 1
    if valid_bars < 20 or total_volume <= 0 or not histogram:
        return empty, {
            "warmup_complete": False, "trusted_volume": True,
            "bar_count": valid_bars, "method": "completed_bar_hlc3_volume_proxy",
        }
    poc_index = max(histogram, key=lambda index: (histogram[index], -index))
    indices = list(range(min(histogram), max(histogram) + 1))
    position = poc_index - indices[0]
    selected = {poc_index}
    accumulated = histogram[poc_index]
    left, right = position - 1, position + 1
    target = total_volume * value_area_ratio
    while accumulated < target and (left >= 0 or right < len(indices)):
        left_volume = histogram.get(indices[left], 0.0) if left >= 0 else -1.0
        right_volume = histogram.get(indices[right], 0.0) if right < len(indices) else -1.0
        if right_volume > left_volume:
            selected.add(indices[right]); accumulated += right_volume; right += 1
        else:
            selected.add(indices[left]); accumulated += left_volume; left -= 1
    area_low = min(selected) * bin_size
    area_high = max(selected) * bin_size
    poc = poc_index * bin_size
    below = [(idx, vol) for idx, vol in histogram.items() if idx * bin_size < close]
    above = [(idx, vol) for idx, vol in histogram.items() if idx * bin_size > close]
    node_below = max(below, key=lambda item: (item[1], item[0]))[0] * bin_size if below else None
    node_above = max(above, key=lambda item: (item[1], -item[0]))[0] * bin_size if above else None
    support_candidates = [value for value in (area_low, node_below) if value <= close]
    resistance_candidates = [value for value in (area_high, node_above) if value > close]
    support = max(support_candidates) if support_candidates else None
    resistance = min(resistance_candidates) if resistance_candidates else None
    values = {
        "volume_profile_poc": poc,
        "volume_area_high": area_high,
        "volume_area_low": area_low,
        "volume_node_above": node_above,
        "volume_node_below": node_below,
        "volume_profile_support": support,
        "volume_profile_resistance": resistance,
        "volume_profile_support_distance_pct": (
            (close - support) / close if support is not None and close > 0 else None
        ),
        "volume_profile_resistance_distance_pct": (
            (resistance - close) / close if resistance is not None and close > 0 else None
        ),
        "volume_profile_coverage": valid_bars / len(rows),
    }
    return values, {
        "warmup_complete": True, "trusted_volume": True,
        "bar_count": len(rows), "valid_bar_count": valid_bars,
        "method": "completed_bar_hlc3_volume_proxy",
        "bin_size": bin_size, "value_area_ratio": value_area_ratio,
        "poc_bin": poc_index, "selected_value_area_bins": sorted(selected),
    }


def _same_slot_volume_ratio(bars, timeframe: str, volume_metadata: Mapping[str, str]):
    """Return (ratio, baseline, samples, trusted) for prior-session same-slot volume."""
    if timeframe not in {"5m", "15m", "30m", "60m"} or not bars:
        return None, None, 0, False
    metadata = dict(volume_metadata or {})
    expected_period = timeframe.removesuffix("m")
    trusted = (
        metadata.get("source") in {"eastmoney_push2his", "akshare_eastmoney_cov_min", "sina_kline"}
        and metadata.get("unit") == "手"
        and metadata.get("mode") == "per_bar"
        and str(metadata.get("period") or "") == expected_period
    )
    if not trusted:
        return None, None, 0, False

    current = bars[-1]
    current_local = current.timestamp.astimezone(EXCHANGE_TZ)
    slot = current_local.strftime("%H:%M")
    prior = [
        bar.volume for bar in bars[:-1]
        if bar.timestamp.astimezone(EXCHANGE_TZ).date() < current_local.date()
        and bar.timestamp.astimezone(EXCHANGE_TZ).strftime("%H:%M") == slot
    ][-10:]
    if len(prior) < 3:
        return None, None, len(prior), True
    baseline = median(prior)
    if not isinstance(baseline, (int, float)) or baseline <= 0:
        return None, None, len(prior), True
    return current.volume / baseline, float(baseline), len(prior), True


DEFAULT_MAX_AGE = {
    "5m": timedelta(minutes=8),
    "15m": timedelta(minutes=20),
    "30m": timedelta(minutes=40),
    "60m": timedelta(minutes=75),
    "1d": timedelta(days=4),
}


class NativeMarketFeatureProvider:
    """Load per-asset/per-timeframe histories and calculate V2 indicators.

    The injected market adapter must expose indicator_request(asset, code,
    timeframe, as_of, limit). The provider is read-only and does not access
    account state, place orders, or write market data.
    """

    def __init__(
        self,
        market_data,
        *,
        indicator_service: IndicatorService | None = None,
        max_age: Mapping[str, timedelta] | None = None,
        history_limit: int = 5000,
    ) -> None:
        self.market_data = market_data
        self.indicator_service = indicator_service or IndicatorService()
        self.max_age = {**DEFAULT_MAX_AGE, **dict(max_age or {})}
        self.history_limit = max(40, min(int(history_limit), 20000))
        if set(self.max_age) - set(SUPPORTED_TIMEFRAMES):
            raise ValueError("unsupported_max_age_timeframe")
        if any(age.total_seconds() < 0 for age in self.max_age.values()):
            raise ValueError("max_age_must_be_non_negative")

    def build(
        self,
        *,
        symbols: Mapping[str, str],
        as_of: datetime,
        timeframes: Sequence[str] = ("5m", "15m", "30m", "1d"),
    ) -> tuple[FeatureSnapshot, ...]:
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("native_feature_as_of_timezone_missing")
        if not symbols:
            raise ValueError("native_feature_symbols_missing")
        if any(asset not in {"bond", "stock", "index", "sector"} or not code
               for asset, code in symbols.items()):
            raise ValueError("native_feature_asset_symbol_invalid")
        periods = tuple(timeframes)
        if not periods or len(set(periods)) != len(periods) or any(
            timeframe not in SUPPORTED_TIMEFRAMES for timeframe in periods
        ):
            raise ValueError("native_feature_timeframes_invalid")

        snapshots: list[FeatureSnapshot] = []
        requests_by_key = {}
        for asset, code in sorted(symbols.items()):
            for timeframe in periods:
                batch_reader = getattr(self.market_data, "indicator_requests", None)
                if callable(batch_reader):
                    batch = batch_reader(
                        asset=asset, codes=(str(code),), timeframe=timeframe,
                        as_of=as_of, limit=self.history_limit,
                    )
                    request = batch[str(code)]
                else:
                    request = self.market_data.indicator_request(
                        asset=asset, code=str(code), timeframe=timeframe,
                        as_of=as_of, limit=self.history_limit,
                    )
                requests_by_key[(asset, str(code), timeframe)] = request

        for asset, code in sorted(symbols.items()):
            for timeframe in periods:
                request = requests_by_key[(asset, str(code), timeframe)]
                request = _v1_session_filtered_request(request)
                indicator = self.indicator_service.calculate(request)
                if indicator.bar_timestamp is None:
                    raise ValueError(f"native_feature_bars_missing:{asset}:{code}:{timeframe}")
                age = elapsed_market_age(as_of, indicator.bar_timestamp, timeframe)
                if age.total_seconds() < 0:
                    raise ValueError(f"native_feature_future_bar:{asset}:{code}:{timeframe}")
                fresh = age <= self.max_age[timeframe]
                feature_payload = indicator.as_features(fresh=fresh)
                meta = feature_payload.get("__meta__", {})
                values = {
                    key: value for key, value in feature_payload.items()
                    if key not in {"__meta__", "bar_timestamp", "timeframe"}
                }
                completed_bars = tuple(bar for bar in request.bars if bar.is_closed)
                if not completed_bars:
                    raise ValueError(f"native_feature_completed_bars_missing:{asset}:{code}:{timeframe}")
                latest = completed_bars[-1]
                previous = completed_bars[-2] if len(completed_bars) >= 2 else None
                values.update({
                    "open": float(latest.open),
                    "high": float(latest.high),
                    "low": float(latest.low),
                    "close": float(latest.close),
                    "volume": float(latest.volume),
                })
                validity = dict(meta.get("feature_validity") or {})
                freshness = dict(meta.get("feature_fresh") or {})
                warmup = dict(meta.get("feature_warmup_complete") or {})
                structure_evidence = None
                if timeframe in {"5m", "15m", "30m", "60m"}:
                    same_slot_ratio, same_slot_baseline, same_slot_samples, volume_trusted = (
                        _same_slot_volume_ratio(completed_bars, timeframe, request.volume_metadata)
                    )
                    values["volume_ratio_same_slot"] = same_slot_ratio
                    validity["volume_ratio_same_slot"] = same_slot_ratio is not None
                    freshness["volume_ratio_same_slot"] = fresh
                    warmup["volume_ratio_same_slot"] = volume_trusted and same_slot_samples >= 3
                    structure_values, structure_evidence = _confirmed_swing_structure(completed_bars)
                    values.update(structure_values)
                    for structure_key, structure_value in structure_values.items():
                        validity[structure_key] = structure_value is not None
                        freshness[structure_key] = fresh
                        warmup[structure_key] = structure_evidence["warmup_complete"]
                    profile_values, profile_evidence = _bar_volume_profile(
                        completed_bars, timeframe, request.volume_metadata,
                    )
                    values.update(profile_values)
                    for profile_key, profile_value in profile_values.items():
                        validity[profile_key] = profile_value is not None
                        freshness[profile_key] = fresh
                        warmup[profile_key] = profile_evidence["warmup_complete"]
                for raw_key in ("open", "high", "low", "close", "volume"):
                    validity[raw_key] = True
                    freshness[raw_key] = fresh
                    warmup[raw_key] = True
                feature_provenance = {}
                for feature_key in values:
                    observed_bar = previous if feature_key.startswith("prev_") else latest
                    if observed_bar is None:
                        continue
                    observed_age = elapsed_market_age(as_of, observed_bar.timestamp, timeframe)
                    freshness[feature_key] = (
                        observed_age.total_seconds() >= 0
                        and observed_age <= self.max_age[timeframe]
                    )
                    feature_provenance[feature_key] = {
                        "asset_type": asset,
                        "symbol": str(code),
                        "timeframe": timeframe,
                        "bar_timestamp": observed_bar.timestamp.isoformat(),
                        "source": indicator.source,
                        "source_revision": indicator.source_revision,
                        "price_basis": indicator.price_basis,
                    }
                    if feature_key == "volume_ratio_same_slot":
                        feature_provenance[feature_key].update({
                            "unit": "ratio",
                            "volume_baseline": same_slot_baseline,
                            "baseline_observations": same_slot_samples,
                            "baseline_method": "median_prior_sessions_same_hhmm",
                            "volume_source": request.volume_metadata.get("source"),
                            "volume_unit": request.volume_metadata.get("unit"),
                            "volume_mode": request.volume_metadata.get("mode"),
                            "volume_period": request.volume_metadata.get("period"),
                        })
                    if feature_key in {
                        "support_price", "resistance_price", "support_distance_pct",
                        "resistance_distance_pct", "support_touch_count",
                        "resistance_touch_count", "risk_reward_to_resistance",
                    } and structure_evidence is not None:
                        feature_provenance[feature_key].update({
                            "unit": "price" if feature_key.endswith("_price") else
                                    "count" if feature_key.endswith("_touch_count") else "ratio",
                            "pivot": structure_evidence[
                                "support" if feature_key.startswith("support_") else "resistance"
                            ],
                            "lookback_left_bars": 3,
                            "confirmation_right_bars": 2,
                            "touch_tolerance_pct": 0.003,
                        })
                    if feature_key.startswith("volume_profile_") or feature_key in {
                        "volume_area_high", "volume_area_low", "volume_node_above",
                        "volume_node_below", "volume_profile_support",
                        "volume_profile_resistance",
                    }:
                        feature_provenance[feature_key].update({
                            "unit": "ratio" if feature_key.endswith("_pct") or feature_key.endswith("_coverage") else "price",
                            "method": profile_evidence["method"],
                            "lookback_bars": 120,
                            "volume_unit": request.volume_metadata.get("unit"),
                            "volume_mode": request.volume_metadata.get("mode"),
                            "volume_period": request.volume_metadata.get("period"),
                            "value_area_ratio": profile_evidence.get("value_area_ratio"),
                        })
                snapshots.append(FeatureSnapshot(
                    asset_type=asset,
                    symbol=str(code),
                    timeframe=timeframe,
                    as_of=as_of,
                    bar_timestamp=indicator.bar_timestamp,
                    source=indicator.source,
                    source_revision=indicator.source_revision,
                    price_basis=indicator.price_basis,
                    closed_bar=meta.get("closed_bar") is True,
                    values=values,
                    feature_validity=validity,
                    feature_fresh=freshness,
                    feature_warmup_complete=warmup,
                    feature_provenance=feature_provenance,
                ))
        return tuple(snapshots)


    def build_aligned(
        self,
        *,
        symbols: Mapping[str, str],
        as_of: datetime,
        timeframe: str = "5m",
        policy: CrossAssetAlignmentPolicy | None = None,
        anchor_asset: str = "bond",
    ) -> AlignedAssetSet:
        """Build and strictly align one completed timeframe across required assets."""
        if timeframe not in self.max_age:
            raise ValueError(f"native_feature_timeframe_not_configured:{timeframe}")
        snapshots = self.build(symbols=symbols, as_of=as_of, timeframes=(timeframe,))
        effective_policy = policy or CrossAssetAlignmentPolicy(
            timeframe=timeframe, max_age=self.max_age[timeframe],
        )
        if effective_policy.timeframe != timeframe:
            raise ValueError("native_feature_alignment_timeframe_mismatch")
        return align_cross_asset_snapshots(
            snapshots, required_assets=symbols, as_of=as_of,
            policy=effective_policy, anchor_asset=anchor_asset,
        )


    def build_multi_timeframe_aligned(
        self,
        *,
        symbols: Mapping[str, str],
        as_of: datetime,
        timeframes: Sequence[str] = ("5m", "15m", "30m", "1d"),
        policies: Mapping[str, CrossAssetAlignmentPolicy] | None = None,
        anchor_asset: str = "bond",
    ) -> AlignedMultiTimeframeAssetSet:
        """Build aligned bond/stock/index snapshots across all requested periods."""
        periods = tuple(timeframes)
        if not periods or any(period not in self.max_age for period in periods):
            raise ValueError("native_feature_multi_timeframe_alignment_periods_invalid")
        snapshots = self.build(symbols=symbols, as_of=as_of, timeframes=periods)
        effective = dict(policies or {
            period: CrossAssetAlignmentPolicy(
                timeframe=period, max_age=self.max_age[period],
            )
            for period in periods
        })
        if set(effective) != set(periods):
            raise ValueError("native_feature_multi_timeframe_policy_coverage_mismatch")
        return align_cross_asset_multi_timeframe_snapshots(
            snapshots, required_assets=symbols, as_of=as_of,
            policies=effective, anchor_asset=anchor_asset,
        )
