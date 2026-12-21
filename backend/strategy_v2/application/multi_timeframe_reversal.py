"""Deterministic multi-timeframe convertible-bond reversal decision semantics.

All inputs are completed-bar, point-in-time features. This module returns intents;
it never mutates an account or advances a tranche without an explicit fill event.
"""
from __future__ import annotations

import math
from typing import Any, Mapping


class ReversalInputError(ValueError):
    pass


def _number(features: Mapping[str, Any], key: str) -> float:
    meta = features.get("__meta__", {})
    validity = meta.get("feature_validity", {}) if isinstance(meta, Mapping) else {}
    freshness = meta.get("feature_fresh", {}) if isinstance(meta, Mapping) else {}
    warmup = meta.get("feature_warmup_complete", {}) if isinstance(meta, Mapping) else {}
    if not all(isinstance(item, Mapping) for item in (validity, freshness, warmup)):
        raise ReversalInputError("feature_quality_metadata_missing")
    if validity.get(key) is not True or freshness.get(key) is not True or warmup.get(key) is not True:
        raise ReversalInputError(f"feature_quality_not_valid:{key}")
    value = features.get(key)
    if (not isinstance(value, (int, float)) or isinstance(value, bool)
            or not math.isfinite(float(value))):
        raise ReversalInputError(f"feature_missing_or_invalid:{key}")
    return float(value)


def _optional_number(features: Mapping[str, Any], key: str) -> float | None:
    try:
        return _number(features, key)
    except ReversalInputError:
        return None


def _bar_quality(features: Mapping[str, Any]) -> None:
    meta = features.get("__meta__")
    if not isinstance(meta, Mapping) or meta.get("closed_bar") is not True:
        raise ReversalInputError("completed_bar_proof_missing")
    if meta.get("fresh") is not True or meta.get("warmup_complete") is not True:
        raise ReversalInputError("feature_snapshot_not_fresh_or_warmed")
    for key in ("source", "source_revision", "price_basis", "bar_timestamp", "as_of"):
        if not isinstance(meta.get(key), str) or not meta[key]:
            raise ReversalInputError(f"feature_provenance_missing:{key}")


def _macd_cross_up(features: Mapping[str, Any], timeframe: str) -> bool:
    return (
        _number(features, f"prev_macd_dif_{timeframe}")
        <= _number(features, f"prev_macd_dea_{timeframe}")
        and _number(features, f"macd_dif_{timeframe}")
        > _number(features, f"macd_dea_{timeframe}")
    )


def _macd_cross_down(features: Mapping[str, Any], timeframe: str) -> bool:
    return (
        _number(features, f"prev_macd_dif_{timeframe}")
        >= _number(features, f"prev_macd_dea_{timeframe}")
        and _number(features, f"macd_dif_{timeframe}")
        < _number(features, f"macd_dea_{timeframe}")
    )


def _trend_grade(features: Mapping[str, Any]) -> tuple[str, float]:
    """30m/60m are regime filters, never prerequisites for an early 5m alert."""
    positive = sum(
        _number(features, f"macd_hist_{tf}") > 0
        and _number(features, f"macd_dif_{tf}") > _number(features, f"macd_dea_{tf}")
        for tf in ("30m", "60m")
    )
    negative = sum(
        _number(features, f"macd_hist_{tf}") < 0
        and _number(features, f"macd_dif_{tf}") < _number(features, f"macd_dea_{tf}")
        for tf in ("30m", "60m")
    )
    if positive == 2:
        return "TAILWIND", 1.0
    if negative == 2:
        return "HEADWIND", 0.2
    if positive == 1 and negative == 0:
        return "SUPPORTIVE", 0.75
    if negative == 1 and positive == 0:
        return "CAUTIOUS", 0.5
    return "MIXED", 0.6


def evaluate_reversal_entry(
    contract: Mapping[str, Any], features: Mapping[str, Any], state: Mapping[str, Any],
) -> dict[str, Any]:
    """Return staged target exposure; filled_stage advances only after actual fills."""
    try:
        _bar_quality(features)
        params = contract.get("parameters", {})
        if not isinstance(params, Mapping):
            raise ReversalInputError("buy_parameters_missing")
        stage = state.get("filled_stage", 0)
        if not isinstance(stage, int) or isinstance(stage, bool) or stage not in (0, 1, 2, 3):
            raise ReversalInputError("filled_stage_invalid")
        hist5 = _number(features, "macd_hist_5m")
        prev_hist5 = _number(features, "prev_macd_hist_5m")
        dif5 = _number(features, "macd_dif_5m")
        dea5 = _number(features, "macd_dea_5m")
        hist15 = _number(features, "macd_hist_15m")
        prev_hist15 = _number(features, "prev_macd_hist_15m")
        dif15 = _number(features, "macd_dif_15m")
        dea15 = _number(features, "macd_dea_15m")
        volume_ratio = _number(features, "volume_ratio_same_slot_5m")
        support_distance = _number(features, "support_distance_pct_5m")
        swing_resistance_distance = _number(features, "resistance_distance_pct_5m")
        profile_resistance_distance = _number(
            features, "volume_profile_resistance_distance_pct_5m",
        )
        resistance_distance = min(swing_resistance_distance, profile_resistance_distance)
        reward_risk = _number(features, "risk_reward_to_resistance_5m")
        profile_support_distance = _number(features, "volume_profile_support_distance_pct_5m")
        trend, trend_cap = _trend_grade(features)

        down_context = hist15 < 0
        hist_improving = hist5 > prev_hist5
        early_cross = _macd_cross_up(features, "5m")
        early_reversal = down_context and hist_improving and early_cross
        volume_ok = volume_ratio >= float(params.get("early_volume_ratio_min", 1.15))
        support_ok = (
            0 <= support_distance <= float(params.get("max_support_distance_pct", 0.015))
            and 0 <= profile_support_distance <= float(params.get("max_support_distance_pct", 0.015))
        )
        space_ok = (
            resistance_distance >= float(params.get("min_resistance_space_pct", 0.01))
            and profile_resistance_distance >= float(params.get("min_resistance_space_pct", 0.01))
            and reward_risk >= float(params.get("min_reward_risk", 1.5))
        )
        confirmation = (
            hist15 > 0 and hist15 > prev_hist15 and dif15 > dea15
        )
        confirmed_trend = trend in {"TAILWIND", "SUPPORTIVE", "MIXED"}
        retest_support = max(
            _number(features, "support_price_5m"),
            _number(features, "volume_profile_support_5m"),
        )
        retest_close = _number(features, "close_5m")
        retest_low = _number(features, "low_5m")
        retest = (
            retest_low <= retest_support * (1.0 + float(params.get("retest_tolerance_pct", 0.3)) / 100.0)
            and retest_close >= retest_support
            and _number(features, "macd_hist_5m") > _number(features, "prev_macd_hist_5m")
            and _number(features, "macd_dif_5m") > _number(features, "macd_dea_5m")
        )

        if stage == 0:
            if not (early_reversal and volume_ok and support_ok and space_ok):
                return {
                    "action": "HOLD", "phase": "BOTTOM_CANDIDATE" if down_context else "NO_DOWNTREND",
                    "reason_code": "EARLY_REVERSAL_NOT_READY",
                    "target_exposure_pct": 0.0, "requested_add_exposure_pct": 0.0,
                    "trend_grade": trend, "evidence": {
                        "down_context": down_context, "hist_improving": hist_improving,
                        "macd_cross_up_5m": early_cross, "volume_ok": volume_ok,
                        "support_ok": support_ok, "space_ok": space_ok,
                    },
                }
            target = min(float(params.get("trial_exposure_pct", 10.0)), trend_cap * 100.0)
            current = float(state.get("filled_exposure_pct", 0.0))
            requested_add = max(0.0, target - current)
            if requested_add <= 0:
                return {"action": "HOLD", "phase": "EARLY_REVERSAL",
                        "reason_code": "TRIAL_TARGET_ALREADY_FILLED",
                        "target_exposure_pct": target, "requested_add_exposure_pct": 0.0}
            return {
                "action": "BUY", "phase": "EARLY_REVERSAL",
                "reason_code": "5M_EARLY_REVERSAL_TRIAL",
                "target_exposure_pct": target, "requested_add_exposure_pct": requested_add, "requested_stage": 1,
                "trend_grade": trend, "evidence": {
                    "macd_hist_5m": hist5, "prev_macd_hist_5m": prev_hist5,
                    "macd_cross_up_5m": early_cross, "macd_hist_15m": hist15,
                    "same_slot_volume_ratio_5m": volume_ratio,
                    "support_distance_pct": support_distance,
                    "resistance_distance_pct": resistance_distance,
                    "reward_risk": reward_risk,
                    "higher_timeframe_is_filter_not_entry_gate": True,
                },
            }

        if stage == 1:
            if not confirmation or not confirmed_trend:
                return {
                    "action": "HOLD", "phase": "EARLY_REVERSAL",
                    "reason_code": "WAIT_15M_CONFIRMATION",
                    "target_exposure_pct": 10.0, "requested_add_exposure_pct": 0.0,
                    "trend_grade": trend, "evidence": {
                        "hist15_positive": hist15 > 0, "hist15_improving": hist15 > prev_hist15,
                        "macd_bullish_15m": dif15 > dea15, "trend_grade": trend,
                    },
                }
            target = min(float(params.get("confirmed_exposure_pct", 20.0)), trend_cap * 100.0)
            current = float(state.get("filled_exposure_pct", 10.0))
            requested_add = max(0.0, target - current)
            if requested_add <= 0:
                return {"action": "HOLD", "phase": "CONFIRMED_15M",
                        "reason_code": "CONFIRMED_TARGET_ALREADY_FILLED",
                        "target_exposure_pct": target, "requested_add_exposure_pct": 0.0}
            return {
                "action": "BUY", "phase": "CONFIRMED_15M",
                "reason_code": "15M_REVERSAL_CONFIRMED_ADD",
                "target_exposure_pct": target,
                "requested_add_exposure_pct": requested_add,
                "requested_stage": 2,
                "trend_grade": trend, "evidence": {"hist15": hist15, "prev_hist15": prev_hist15},
            }

        if stage == 2:
            if not confirmation or not retest or trend == "HEADWIND":
                return {
                    "action": "HOLD", "phase": "TREND_HOLD",
                    "reason_code": "WAIT_TREND_RETEST",
                    "target_exposure_pct": float(state.get("filled_exposure_pct", 20.0)),
                    "requested_add_exposure_pct": 0.0, "trend_grade": trend,
                    "evidence": {"retest_held": retest, "trend_grade": trend},
                }
            target = min(float(params.get("full_exposure_pct", 30.0)), trend_cap * 100.0)
            current = float(state.get("filled_exposure_pct", 20.0))
            return {
                "action": "BUY", "phase": "TREND_HOLD",
                "reason_code": "PULLBACK_HOLD_ADD",
                "target_exposure_pct": target,
                "requested_add_exposure_pct": max(0.0, target - current), "requested_stage": 3,
                "trend_grade": trend, "evidence": {"retest_held": True},
            }
        if stage == 3:
            return {"action": "HOLD", "phase": "TREND_HOLD",
                    "reason_code": "FULL_TARGET_EXPOSURE_REACHED",
                    "target_exposure_pct": float(params.get("full_exposure_pct", 30.0)),
                    "requested_add_exposure_pct": 0.0}
        raise ReversalInputError("unsupported_filled_stage")
    except (ReversalInputError, TypeError, ValueError, OverflowError) as exc:
        return {
            "action": "BLOCKED", "phase": "UNKNOWN",
            "reason_code": "REVERSAL_ENTRY_DATA_BLOCKED",
            "reason": str(exc), "target_exposure_pct": 0.0,
            "requested_add_exposure_pct": 0.0,
        }


def evaluate_reversal_exit(
    contract: Mapping[str, Any], features: Mapping[str, Any],
    state: Mapping[str, Any], risk_state: Mapping[str, Any],
) -> dict[str, Any]:
    """Priority: hard risk -> structural stop -> 15m reversal failure -> 5m exit -> profit trim."""
    try:
        if state.get("has_position") is not True:
            return {"action": "HOLD", "reason_code": "NO_POSITION", "exit_ratio": 0.0}
        params = contract.get("parameters", {})
        if not isinstance(params, Mapping):
            raise ReversalInputError("sell_parameters_missing")
        max_loss = float(params.get("max_trade_loss_pct", 2.0))
        pnl = risk_state.get("unrealized_pnl_pct")
        if (risk_state.get("stop_triggered") is True
                or (isinstance(pnl, (int, float)) and not isinstance(pnl, bool) and pnl <= -max_loss)):
            return {"action": "EXIT", "reason_code": "HARD_RISK_EXIT", "exit_ratio": 1.0, "priority": 1}
        _bar_quality(features)
        close5 = _number(features, "close_5m")
        swing_support = _number(features, "support_price_5m")
        profile_support = _optional_number(features, "volume_profile_support_5m")
        support = max(swing_support, profile_support) if profile_support is not None else swing_support
        hist5 = _number(features, "macd_hist_5m")
        prev_hist5 = _number(features, "prev_macd_hist_5m")
        dif5 = _number(features, "macd_dif_5m")
        dea5 = _number(features, "macd_dea_5m")
        hist15 = _number(features, "macd_hist_15m")
        prev_hist15 = _number(features, "prev_macd_hist_15m")
        swing_resistance_distance = _number(features, "resistance_distance_pct_5m")
        profile_resistance_distance = _optional_number(
            features, "volume_profile_resistance_distance_pct_5m",
        )
        resistance_distance = (
            min(swing_resistance_distance, profile_resistance_distance)
            if profile_resistance_distance is not None else swing_resistance_distance
        )

        if close5 < support:
            return {"action": "EXIT", "reason_code": "SUPPORT_STRUCTURE_BROKEN",
                    "exit_ratio": 1.0, "priority": 2, "evidence": {"close_5m": close5, "support": support}}
        if hist15 < prev_hist15 and hist15 < 0 and _macd_cross_down(features, "15m"):
            return {"action": "EXIT", "reason_code": "15M_REVERSAL_FAILED",
                    "exit_ratio": 1.0, "priority": 3}
        if _macd_cross_down(features, "5m"):
            persisted_exit_state = state.get("first_exit_filled")
            if not isinstance(persisted_exit_state, bool):
                return {
                    "action": "BLOCKED", "reason_code": "REVERSAL_FILL_STATE_UNAVAILABLE",
                    "reason": "5m 顶部退出需要从不可变成交账本恢复分批退出状态",
                    "exit_ratio": 0.0, "priority": 4,
                }
            already_reduced = persisted_exit_state
            return {
                "action": "EXIT" if already_reduced else "REDUCE",
                "reason_code": "5M_TOP_REVERSAL_EXIT" if already_reduced else "5M_TOP_REVERSAL_TRIM",
                "exit_ratio": 1.0 if already_reduced else float(params.get("first_exit_ratio", 0.5)),
                "priority": 4,
            }
        if hist5 > 0 and hist5 < prev_hist5:
            return {"action": "HOLD", "reason_code": "5M_MOMENTUM_WARNING",
                    "exit_ratio": 0.0, "priority": 5, "warning": True}
        if resistance_distance <= float(params.get("resistance_trim_distance_pct", 0.003)):
            if risk_state.get("unrealized_pnl_pct", 0.0) > 0:
                return {"action": "REDUCE", "reason_code": "RESISTANCE_PROFIT_TRIM",
                        "exit_ratio": float(params.get("resistance_trim_ratio", 0.3)), "priority": 6}
        return {"action": "HOLD", "reason_code": "REVERSAL_TREND_HOLD",
                "exit_ratio": 0.0, "priority": 99}
    except (ReversalInputError, TypeError, ValueError, OverflowError) as exc:
        # Missing market evidence must not prevent risk-reducing actions, but it
        # must never authorize a new discretionary exit or a new entry.
        return {"action": "BLOCKED", "reason_code": "REVERSAL_EXIT_DATA_BLOCKED",
                "reason": str(exc), "exit_ratio": 0.0}


def apply_reversal_fill(
    state: Mapping[str, Any], *, side: str, filled_exposure_pct: float,
    requested_stage: int | None = None,
    stage_targets: tuple[float, float, float] = (10.0, 20.0, 30.0),
    exit_reason: str | None = None,
) -> dict[str, Any]:
    """Advance lifecycle only from confirmed fills; partial fills never jump a stage."""
    if side not in {"BUY", "SELL"}:
        raise ValueError("side must be BUY or SELL")
    if (not isinstance(filled_exposure_pct, (int, float)) or isinstance(filled_exposure_pct, bool)
            or not math.isfinite(float(filled_exposure_pct)) or filled_exposure_pct <= 0):
        raise ValueError("filled_exposure_pct must be finite and positive")
    if (
        not isinstance(stage_targets, (list, tuple)) or len(stage_targets) != 3
        or any(
            not isinstance(value, (int, float)) or isinstance(value, bool)
            or not math.isfinite(float(value)) or float(value) <= 0
            for value in stage_targets
        )
        or tuple(sorted(float(value) for value in stage_targets)) != tuple(float(value) for value in stage_targets)
    ):
        raise ValueError("stage_targets must be three positive increasing exposure percentages")
    result = dict(state)
    current = float(result.get("filled_exposure_pct", 0.0))
    if side == "BUY":
        if requested_stage not in (1, 2, 3):
            raise ValueError("BUY fill requires requested_stage 1..3")
        expected = int(result.get("filled_stage", 0)) + 1
        if requested_stage != expected:
            raise ValueError("BUY fill stage is not the next lifecycle stage")
        result["filled_exposure_pct"] = min(100.0, current + float(filled_exposure_pct))
        if result["filled_exposure_pct"] + 1e-9 >= float(stage_targets[requested_stage - 1]):
            result["filled_stage"] = requested_stage
    else:
        if filled_exposure_pct > current + 1e-9:
            raise ValueError("SELL fill exceeds held exposure")
        result["filled_exposure_pct"] = max(0.0, current - float(filled_exposure_pct))
        if exit_reason == "5M_TOP_REVERSAL_TRIM":
            result["first_exit_filled"] = True
        if result["filled_exposure_pct"] <= 1e-9:
            result["filled_stage"] = 0
            result["first_exit_filled"] = False
    return result


def scale_reversal_entry_quantity(
    max_quantity: int, *, requested_add_exposure_pct: float,
    current_exposure_pct: float, single_bond_limit_pct: float, lot_size: int = 10,
) -> int:
    """Scale a caller's risk-budget ceiling to the remaining requested tranche."""
    if not isinstance(max_quantity, int) or isinstance(max_quantity, bool) or max_quantity <= 0:
        return 0
    if not isinstance(lot_size, int) or isinstance(lot_size, bool) or lot_size <= 0:
        return 0
    numbers = (requested_add_exposure_pct, current_exposure_pct, single_bond_limit_pct)
    if any(
        not isinstance(value, (int, float)) or isinstance(value, bool)
        or not math.isfinite(float(value)) for value in numbers
    ):
        return 0
    remaining = float(single_bond_limit_pct) - float(current_exposure_pct)
    requested = float(requested_add_exposure_pct)
    if remaining <= 0 or requested <= 0 or requested > remaining + 1e-9:
        return 0
    ratio = min(1.0, requested / remaining)
    return (int(max_quantity * ratio) // lot_size) * lot_size


def reversal_exit_quantity(position_quantity: int, *, exit_ratio: float, lot_size: int = 10) -> int:
    """Convert a proportional exit into exchange-lot quantity; tiny positions exit whole."""
    if not isinstance(position_quantity, int) or isinstance(position_quantity, bool) or position_quantity <= 0:
        return 0
    if not isinstance(lot_size, int) or isinstance(lot_size, bool) or lot_size <= 0:
        return 0
    if (
        not isinstance(exit_ratio, (int, float)) or isinstance(exit_ratio, bool)
        or not math.isfinite(float(exit_ratio)) or not 0 < float(exit_ratio) <= 1
    ):
        return 0
    if position_quantity <= lot_size:
        return position_quantity
    requested = int(position_quantity * float(exit_ratio))
    return min(position_quantity, max(lot_size, (requested // lot_size) * lot_size))


def reversal_selection_factors(features: Mapping[str, Any]) -> dict[str, float | None]:
    """Produce raw, unit-aware ranking inputs; rank_candidates applies cross-universe percentiles."""
    factor_map = {
        "oversold_15m": ("macd_hist_15m", -1.0),
        "early_momentum_5m": ("macd_hist_5m", 1.0),
        "same_slot_volume_5m": ("volume_ratio_same_slot_5m", 1.0),
        "support_proximity_5m": ("support_distance_pct_5m", -1.0),
        "upside_space_5m": ("resistance_distance_pct_5m", 1.0),
        "reward_risk_5m": ("risk_reward_to_resistance_5m", 1.0),
        "volume_profile_support_proximity_5m": ("volume_profile_support_distance_pct_5m", -1.0),
        "volume_profile_resistance_space_5m": ("volume_profile_resistance_distance_pct_5m", 1.0),
    }
    result: dict[str, float | None] = {}
    for factor, (key, direction) in factor_map.items():
        try:
            result[factor] = _number(features, key) * direction
        except ReversalInputError:
            result[factor] = None
    try:
        result["support_touch_strength_5m"] = min(
            5.0, max(0.0, _number(features, "support_touch_count_5m")),
        ) / 5.0
    except ReversalInputError:
        result["support_touch_strength_5m"] = None
    try:
        result["resistance_touch_penalty_5m"] = -min(
            5.0, max(0.0, _number(features, "resistance_touch_count_5m")),
        ) / 5.0
    except ReversalInputError:
        result["resistance_touch_penalty_5m"] = None
    return result


__all__ = [
    "ReversalInputError", "evaluate_reversal_entry", "evaluate_reversal_exit",
    "apply_reversal_fill", "reversal_selection_factors",
    "scale_reversal_entry_quantity", "reversal_exit_quantity",
]
