"""Deterministic CB5M accumulation -> breakout -> retest -> exit state machine.

This domain module consumes already validated, completed 5-minute observations.
It does not read market data, calculate indicators, evaluate account risk, or place orders.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from math import isfinite
from typing import Literal, Mapping


class CB5MPhase(str, Enum):
    NONE = "NONE"
    WATCH_ACCUMULATION = "WATCH_ACCUMULATION"
    BREAKOUT_CANDIDATE = "BREAKOUT_CANDIDATE"
    PULLBACK_WAIT = "PULLBACK_WAIT"
    RETEST_CONFIRMED = "RETEST_CONFIRMED"
    TRIGGERED = "TRIGGERED"
    EXIT_WATCH = "EXIT_WATCH"
    CLOSED_BY_RULE = "CLOSED_BY_RULE"
    INVALIDATED = "INVALIDATED"
    EXPIRED = "EXPIRED"


class GateStatus(str, Enum):
    PASS = "PASS"
    BLOCKED = "BLOCKED"
    UNKNOWN = "UNKNOWN"


class ObservationQuality(str, Enum):
    VALID = "VALID"
    BLOCKED = "BLOCKED"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class CB5MConfig:
    """Immutable research parameters loaded from a versioned strategy asset."""

    accumulation_window_bars: int
    accumulation_max_bars: int
    accumulation_max_range_pct: float
    ma_compression_max_pct: float
    volume_contraction_max_ratio: float
    breakout_volume_min_ratio: float
    breakout_max_bars: int
    pullback_max_bars: int
    pullback_tolerance_pct: float
    trigger_max_bars: int
    require_retest: bool
    require_stock_confirmation: bool
    stop_on_breakout_low: bool
    opening_noise_bars: int
    new_trigger_cutoff_local: str
    false_breakout_window_bars: int | None = None
    false_breakout_min_mfe_pct: float | None = None
    false_breakout_volume_contraction_ratio: float | None = None
    false_breakout_price_stall_max_pct: float | None = None
    false_breakout_underlying_weak_max_pct: float | None = None
    shadow_extra_slippage_bps: float | None = None
    shadow_fee_bps_per_side: float | None = None
    shadow_minimum_notional: float | None = None

    @classmethod
    def from_mapping(cls, values: Mapping[str, object]) -> "CB5MConfig":
        if not isinstance(values, Mapping):
            raise ValueError("cb5m_config_must_be_mapping")
        required = {
            "accumulation_window_bars", "accumulation_max_bars",
            "accumulation_max_range_pct", "ma_compression_max_pct",
            "volume_contraction_max_ratio", "breakout_volume_min_ratio",
            "breakout_max_bars", "pullback_max_bars", "pullback_tolerance_pct",
            "trigger_max_bars", "require_retest", "require_stock_confirmation",
            "stop_on_breakout_low", "opening_noise_bars", "new_trigger_cutoff_local",
        }
        optional = {
            "false_breakout_window_bars", "false_breakout_min_mfe_pct",
            "false_breakout_volume_contraction_ratio",
            "false_breakout_price_stall_max_pct",
            "false_breakout_underlying_weak_max_pct",
            "shadow_extra_slippage_bps", "shadow_fee_bps_per_side",
            "shadow_minimum_notional",
        }
        if not required.issubset(values) or set(values) - required - optional:
            raise ValueError(f"cb5m_config_fields_mismatch:missing={sorted(required-set(values))}:extra={sorted(set(values)-required-optional)}")
        return cls(**dict(values))

    def __post_init__(self) -> None:
        for name in ("accumulation_window_bars", "accumulation_max_bars",
                     "breakout_max_bars", "pullback_max_bars", "trigger_max_bars"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 10000:
                raise ValueError(f"invalid_{name}")
        if self.accumulation_max_bars < self.accumulation_window_bars:
            raise ValueError("accumulation_max_bars_must_cover_window")
        for name, minimum, maximum in (
            ("accumulation_max_range_pct", 0.0001, 0.50),
            ("ma_compression_max_pct", 0.0001, 0.20),
            ("volume_contraction_max_ratio", 0.01, 2.0),
            ("breakout_volume_min_ratio", 1.0, 20.0),
            ("pullback_tolerance_pct", 0.0, 0.10),
        ):
            value = getattr(self, name)
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not isfinite(float(value)) or not minimum <= float(value) <= maximum:
                raise ValueError(f"invalid_{name}")
        for name in ("require_retest", "require_stock_confirmation", "stop_on_breakout_low"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name}_must_be_boolean")
        if not isinstance(self.opening_noise_bars, int) or isinstance(self.opening_noise_bars, bool) or not 0 <= self.opening_noise_bars <= 10:
            raise ValueError("invalid_opening_noise_bars")
        if self.false_breakout_window_bars is not None and (
            not isinstance(self.false_breakout_window_bars, int)
            or isinstance(self.false_breakout_window_bars, bool)
            or self.false_breakout_window_bars not in {3, 6}
        ):
            raise ValueError("invalid_false_breakout_window_bars")
        for name, minimum, maximum in (
            ("false_breakout_min_mfe_pct", 0.0, 20.0),
            ("false_breakout_volume_contraction_ratio", 0.01, 2.0),
            ("false_breakout_price_stall_max_pct", 0.0, 5.0),
            ("false_breakout_underlying_weak_max_pct", -20.0, 20.0),
        ):
            value = getattr(self, name)
            if value is not None and (
                not isinstance(value, (int, float)) or isinstance(value, bool)
                or not isfinite(float(value)) or not minimum <= float(value) <= maximum
            ):
                raise ValueError(f"invalid_{name}")
        evaluation_fields = (
            self.false_breakout_window_bars,
            self.false_breakout_min_mfe_pct,
            self.false_breakout_volume_contraction_ratio,
            self.false_breakout_price_stall_max_pct,
            self.false_breakout_underlying_weak_max_pct,
        )
        if any(value is not None for value in evaluation_fields) and any(
            value is None for value in evaluation_fields
        ):
            raise ValueError("false_breakout_config_must_be_complete")
        for name, minimum, maximum in (
            ("shadow_extra_slippage_bps", 0.0, 500.0),
            ("shadow_fee_bps_per_side", 0.0, 500.0),
            ("shadow_minimum_notional", 1.0, 1000000000.0),
        ):
            value = getattr(self, name)
            if value is not None and (
                not isinstance(value, (int, float)) or isinstance(value, bool)
                or not isfinite(float(value)) or not minimum <= float(value) <= maximum
            ):
                raise ValueError(f"invalid_{name}")
        shadow_cost_fields = (
            self.shadow_extra_slippage_bps,
            self.shadow_fee_bps_per_side,
            self.shadow_minimum_notional,
        )
        if any(value is not None for value in shadow_cost_fields) and any(
            value is None for value in shadow_cost_fields
        ):
            raise ValueError("shadow_execution_cost_config_must_be_complete")
        if (not isinstance(self.new_trigger_cutoff_local, str)
                or len(self.new_trigger_cutoff_local) != 5
                or self.new_trigger_cutoff_local[2] != ":"
                or not self.new_trigger_cutoff_local[:2].isdigit()
                or not self.new_trigger_cutoff_local[3:].isdigit()
                or not 0 <= int(self.new_trigger_cutoff_local[:2]) <= 23
                or not 0 <= int(self.new_trigger_cutoff_local[3:]) <= 59):
            raise ValueError("invalid_new_trigger_cutoff_local")

@dataclass(frozen=True, slots=True)
class CB5MState:
    strategy_id: str
    strategy_version: int
    symbol: str
    phase: CB5MPhase = CB5MPhase.NONE
    entered_bar_index: int | None = None
    last_bar_index: int | None = None
    last_bar_timestamp: datetime | None = None
    platform_high: float | None = None
    platform_low: float | None = None
    invalidation_price: float | None = None
    breakout_high: float | None = None
    breakout_low: float | None = None
    trigger_bar_index: int | None = None
    reason_code: str = "INITIAL"
    scope_id: str = "shadow"

    def __post_init__(self) -> None:
        if not all(isinstance(v, str) and v.strip()
                   for v in (self.strategy_id, self.symbol, self.scope_id)):
            raise ValueError("strategy_id/symbol/scope_id_required")
        if not isinstance(self.strategy_version, int) or isinstance(self.strategy_version, bool) or self.strategy_version < 1:
            raise ValueError("strategy_version_must_be_positive")
        for name in ("entered_bar_index", "last_bar_index", "trigger_bar_index"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 0):
                raise ValueError(f"invalid_{name}")
        if not isinstance(self.phase, CB5MPhase):
            raise ValueError("phase_must_be_cb5m_phase")
        if self.last_bar_timestamp is not None and (
            self.last_bar_timestamp.tzinfo is None or self.last_bar_timestamp.utcoffset() is None
        ):
            raise ValueError("last_bar_timestamp_must_be_timezone_aware")
        for name in ("platform_high", "platform_low", "invalidation_price", "breakout_high", "breakout_low"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, (int, float)) or isinstance(value, bool) or not isfinite(float(value)) or value <= 0):
                raise ValueError(f"invalid_{name}")


@dataclass(frozen=True, slots=True)
class CB5MObservation:
    bar_timestamp: datetime
    bar_index: int
    completed: bool
    quality: ObservationQuality
    accumulation: bool | None = None
    breakout: bool | None = None
    stock_confirm: bool | None = None
    retest_confirm: bool | None = None
    invalidated: bool | None = None
    continuation: bool | None = None
    exit_signal: bool | None = None
    risk_gate: GateStatus = GateStatus.UNKNOWN
    close: float | None = None
    high: float | None = None
    low: float | None = None
    platform_high: float | None = None
    platform_low: float | None = None
    invalidation_price: float | None = None

    def __post_init__(self) -> None:
        if self.bar_timestamp.tzinfo is None or self.bar_timestamp.utcoffset() is None:
            raise ValueError("bar_timestamp_must_be_timezone_aware")
        if not isinstance(self.completed, bool):
            raise ValueError("completed_must_be_boolean")
        if not isinstance(self.quality, ObservationQuality) or not isinstance(self.risk_gate, GateStatus):
            raise ValueError("quality_and_risk_gate_must_use_contract_enums")
        if not isinstance(self.bar_index, int) or isinstance(self.bar_index, bool) or self.bar_index < 0:
            raise ValueError("bar_index_must_be_non_negative")
        for name in ("close", "high", "low", "platform_high", "platform_low", "invalidation_price"):
            value = getattr(self, name)
            if value is not None and (
                not isinstance(value, (int, float)) or isinstance(value, bool)
                or not isfinite(float(value)) or value <= 0
            ):
                raise ValueError(f"invalid_{name}")
        for name in ("accumulation", "breakout", "stock_confirm", "retest_confirm",
                     "invalidated", "continuation", "exit_signal"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, bool):
                raise ValueError(f"{name}_must_be_bool_or_none")


@dataclass(frozen=True, slots=True)
class CB5MTransition:
    state: CB5MState
    changed: bool
    decision: Literal["ADVANCED", "NOOP", "BLOCKED", "UNKNOWN"]
    reason_code: str
    triggered: bool = False


def _cursor(state: CB5MState, observation: CB5MObservation, **changes: object) -> CB5MState:
    return replace(state, last_bar_index=observation.bar_index,
                   last_bar_timestamp=observation.bar_timestamp, **changes)


def advance_cb5m_state(
    state: CB5MState,
    observation: CB5MObservation,
    config: CB5MConfig,
) -> CB5MTransition:
    """Apply one completed 5m observation; duplicate/out-of-order bars are no-ops.

    UNKNOWN/BLOCKED observations never create a signal. They advance the observed
    cursor while preserving the current phase, so a replay cannot later reuse the
    same bar as if it had not already been inspected.
    """
    if not observation.completed:
        return CB5MTransition(state, False, "BLOCKED", "BAR_NOT_COMPLETED")
    if state.last_bar_timestamp is not None:
        if observation.bar_timestamp == state.last_bar_timestamp:
            return CB5MTransition(state, False, "NOOP", "DUPLICATE_BAR")
        if observation.bar_timestamp < state.last_bar_timestamp:
            return CB5MTransition(state, False, "NOOP", "OUT_OF_ORDER_BAR")
        if state.last_bar_index is not None and observation.bar_index <= state.last_bar_index:
            return CB5MTransition(state, False, "NOOP", "BAR_INDEX_NOT_INCREASING")
    if observation.quality is ObservationQuality.UNKNOWN:
        next_state = _cursor(state, observation, reason_code="REQUIRED_DATA_UNKNOWN")
        return CB5MTransition(next_state, next_state != state, "UNKNOWN", "REQUIRED_DATA_UNKNOWN")
    if observation.quality is ObservationQuality.BLOCKED:
        next_state = _cursor(state, observation, reason_code="DATA_QUALITY_BLOCKED")
        return CB5MTransition(next_state, next_state != state, "BLOCKED", "DATA_QUALITY_BLOCKED")

    phase = state.phase
    elapsed = 0 if state.entered_bar_index is None else observation.bar_index - state.entered_bar_index
    if phase is CB5MPhase.NONE:
        if observation.accumulation is None:
            next_state = _cursor(state, observation, reason_code="ACCUMULATION_CONDITION_UNKNOWN")
            return CB5MTransition(next_state, next_state != state, "UNKNOWN", "ACCUMULATION_CONDITION_UNKNOWN")
        if observation.accumulation is True:
            if observation.platform_high is None or observation.platform_low is None or observation.invalidation_price is None:
                next_state = _cursor(state, observation, reason_code="ACCUMULATION_STRUCTURE_MISSING")
                return CB5MTransition(next_state, next_state != state, "UNKNOWN", "ACCUMULATION_STRUCTURE_MISSING")
            if observation.platform_high <= observation.platform_low:
                next_state = _cursor(state, observation, reason_code="INVALID_PLATFORM_RANGE")
                return CB5MTransition(next_state, next_state != state, "BLOCKED", "INVALID_PLATFORM_RANGE")
            next_state = _cursor(
                state, observation, phase=CB5MPhase.WATCH_ACCUMULATION,
                entered_bar_index=observation.bar_index,
                platform_high=observation.platform_high, platform_low=observation.platform_low,
                invalidation_price=observation.invalidation_price, reason_code="ACCUMULATION_ACCEPTED",
            )
            return CB5MTransition(next_state, True, "ADVANCED", "ACCUMULATION_ACCEPTED")
        next_state = _cursor(state, observation, reason_code="NO_ACCUMULATION")
        return CB5MTransition(next_state, next_state != state, "NOOP", "NO_ACCUMULATION")

    terminal_phase = phase in {CB5MPhase.CLOSED_BY_RULE, CB5MPhase.INVALIDATED, CB5MPhase.EXPIRED}
    if not terminal_phase and (observation.invalidated is True or (
        state.invalidation_price is not None and observation.close is not None
        and observation.close < state.invalidation_price
    )):
        next_state = _cursor(state, observation, phase=CB5MPhase.INVALIDATED, reason_code="STRUCTURE_INVALIDATED")
        return CB5MTransition(next_state, True, "ADVANCED", "STRUCTURE_INVALIDATED")
    
    if phase is CB5MPhase.WATCH_ACCUMULATION:
        if elapsed > config.accumulation_max_bars:
            next_state = _cursor(state, observation, phase=CB5MPhase.EXPIRED, reason_code="ACCUMULATION_TIMEOUT")
            return CB5MTransition(next_state, True, "ADVANCED", "ACCUMULATION_TIMEOUT")
        if observation.breakout is True:
            if observation.stock_confirm is not True:
                reason = "STOCK_CONFIRM_UNKNOWN" if observation.stock_confirm is None else "STOCK_CONFIRM_FAILED"
                next_state = _cursor(state, observation, reason_code=reason)
                decision = "UNKNOWN" if observation.stock_confirm is None else "NOOP"
                return CB5MTransition(next_state, next_state != state, decision, reason)
            if observation.high is None or observation.low is None or observation.close is None:
                next_state = _cursor(state, observation, reason_code="BREAKOUT_BAR_FIELDS_MISSING")
                return CB5MTransition(next_state, next_state != state, "UNKNOWN", "BREAKOUT_BAR_FIELDS_MISSING")
            next_state = _cursor(state, observation, phase=CB5MPhase.BREAKOUT_CANDIDATE,
                                 entered_bar_index=observation.bar_index,
                                 breakout_high=observation.high, breakout_low=observation.low,
                                 reason_code="BREAKOUT_CANDIDATE_ACCEPTED")
            return CB5MTransition(next_state, True, "ADVANCED", "BREAKOUT_CANDIDATE_ACCEPTED")
        reason = "BREAKOUT_CONDITION_UNKNOWN" if observation.breakout is None else "WAITING_BREAKOUT"
        next_state = _cursor(state, observation, reason_code=reason)
        decision = "UNKNOWN" if observation.breakout is None else "NOOP"
        return CB5MTransition(next_state, next_state != state, decision, reason)

    if phase is CB5MPhase.BREAKOUT_CANDIDATE:
        if elapsed > config.breakout_max_bars:
            next_state = _cursor(state, observation, phase=CB5MPhase.EXPIRED, reason_code="BREAKOUT_TIMEOUT")
            return CB5MTransition(next_state, True, "ADVANCED", "BREAKOUT_TIMEOUT")
        if observation.continuation is True:
            next_state = _cursor(state, observation,
                                 phase=CB5MPhase.PULLBACK_WAIT if config.require_retest else CB5MPhase.RETEST_CONFIRMED,
                                 entered_bar_index=observation.bar_index,
                                 reason_code="BREAKOUT_CONTINUED")
            return CB5MTransition(next_state, True, "ADVANCED", "BREAKOUT_CONTINUED")
        reason = "BREAKOUT_CONTINUATION_UNKNOWN" if observation.continuation is None else "WAITING_BREAKOUT_CONTINUATION"
        next_state = _cursor(state, observation, reason_code=reason)
        decision = "UNKNOWN" if observation.continuation is None else "NOOP"
        return CB5MTransition(next_state, next_state != state, decision, reason)

    if phase is CB5MPhase.PULLBACK_WAIT:
        if elapsed > config.pullback_max_bars:
            next_state = _cursor(state, observation, phase=CB5MPhase.EXPIRED, reason_code="PULLBACK_TIMEOUT")
            return CB5MTransition(next_state, True, "ADVANCED", "PULLBACK_TIMEOUT")
        if observation.retest_confirm is True:
            next_state = _cursor(state, observation, phase=CB5MPhase.RETEST_CONFIRMED,
                                 entered_bar_index=observation.bar_index, reason_code="RETEST_CONFIRMED")
            return CB5MTransition(next_state, True, "ADVANCED", "RETEST_CONFIRMED")
        if observation.retest_confirm is False:
            next_state = _cursor(state, observation, phase=CB5MPhase.INVALIDATED,
                                 reason_code="RETEST_FAILED")
            return CB5MTransition(next_state, True, "ADVANCED", "RETEST_FAILED")
        next_state = _cursor(state, observation, reason_code="WAITING_RETEST")
        return CB5MTransition(next_state, next_state != state, "UNKNOWN", "WAITING_RETEST")

    if phase is CB5MPhase.RETEST_CONFIRMED:
        if elapsed > config.trigger_max_bars:
            next_state = _cursor(state, observation, phase=CB5MPhase.EXPIRED,
                                 reason_code="RISK_GATE_WAIT_TIMEOUT")
            return CB5MTransition(next_state, True, "ADVANCED", "RISK_GATE_WAIT_TIMEOUT")
        if observation.risk_gate is GateStatus.UNKNOWN:
            next_state = _cursor(state, observation, reason_code="RISK_GATE_UNKNOWN")
            return CB5MTransition(next_state, next_state != state, "UNKNOWN", "RISK_GATE_UNKNOWN")
        if observation.risk_gate is GateStatus.BLOCKED:
            next_state = _cursor(state, observation, reason_code="RISK_GATE_BLOCKED")
            return CB5MTransition(next_state, next_state != state, "BLOCKED", "RISK_GATE_BLOCKED")
        next_state = _cursor(state, observation, phase=CB5MPhase.TRIGGERED,
                             trigger_bar_index=observation.bar_index, entered_bar_index=observation.bar_index,
                             reason_code="SHADOW_TRIGGERED")
        return CB5MTransition(next_state, True, "ADVANCED", "SHADOW_TRIGGERED", triggered=True)

    if phase is CB5MPhase.TRIGGERED:
        next_state = _cursor(state, observation, phase=CB5MPhase.EXIT_WATCH,
                             entered_bar_index=observation.bar_index, reason_code="EXIT_WATCH_STARTED")
        return CB5MTransition(next_state, True, "ADVANCED", "EXIT_WATCH_STARTED")

    if phase is CB5MPhase.EXIT_WATCH:
        elapsed_trigger = 0 if state.trigger_bar_index is None else observation.bar_index - state.trigger_bar_index
        broke_breakout_low = (
            config.stop_on_breakout_low and state.breakout_low is not None
            and observation.close is not None and observation.close < state.breakout_low
        )
        if observation.exit_signal is True or broke_breakout_low:
            next_state = _cursor(state, observation, phase=CB5MPhase.CLOSED_BY_RULE,
                                 reason_code="EXIT_RULE_TRIGGERED")
            return CB5MTransition(next_state, True, "ADVANCED", "EXIT_RULE_TRIGGERED")
        if elapsed_trigger > config.trigger_max_bars:
            next_state = _cursor(state, observation, phase=CB5MPhase.EXPIRED,
                                 reason_code="TRIGGER_TIMEOUT")
            return CB5MTransition(next_state, True, "ADVANCED", "TRIGGER_TIMEOUT")
        if observation.exit_signal is None:
            next_state = _cursor(state, observation, reason_code="EXIT_CONDITION_UNKNOWN")
            return CB5MTransition(next_state, next_state != state, "UNKNOWN", "EXIT_CONDITION_UNKNOWN")
        next_state = _cursor(state, observation, reason_code="EXIT_WATCHING")
        return CB5MTransition(next_state, next_state != state, "NOOP", "EXIT_WATCHING")

    # A new, explicitly qualified accumulation observation starts a fresh cycle.
    if phase in {CB5MPhase.CLOSED_BY_RULE, CB5MPhase.INVALIDATED, CB5MPhase.EXPIRED}:
        if observation.accumulation is None:
            next_state = _cursor(state, observation, reason_code="REENTRY_CONDITION_UNKNOWN")
            return CB5MTransition(next_state, next_state != state, "UNKNOWN", "REENTRY_CONDITION_UNKNOWN")
        if observation.accumulation is True:
            if observation.platform_high is None or observation.platform_low is None or observation.invalidation_price is None:
                next_state = _cursor(state, observation, reason_code="REENTRY_STRUCTURE_MISSING")
                return CB5MTransition(next_state, next_state != state, "UNKNOWN", "REENTRY_STRUCTURE_MISSING")
            if observation.platform_high <= observation.platform_low:
                next_state = _cursor(state, observation, reason_code="INVALID_REENTRY_PLATFORM")
                return CB5MTransition(next_state, next_state != state, "BLOCKED", "INVALID_REENTRY_PLATFORM")
            next_state = _cursor(
                state, observation, phase=CB5MPhase.WATCH_ACCUMULATION,
                entered_bar_index=observation.bar_index, platform_high=observation.platform_high,
                platform_low=observation.platform_low, invalidation_price=observation.invalidation_price,
                breakout_high=None, breakout_low=None, trigger_bar_index=None,
                reason_code="NEW_ACCUMULATION_CYCLE",
            )
            return CB5MTransition(next_state, True, "ADVANCED", "NEW_ACCUMULATION_CYCLE")
        next_state = _cursor(state, observation, reason_code="TERMINAL_STATE_WAITING_REENTRY")
        return CB5MTransition(next_state, next_state != state, "NOOP", "TERMINAL_STATE_WAITING_REENTRY")
    next_state = _cursor(state, observation, reason_code="TERMINAL_STATE")
    return CB5MTransition(next_state, next_state != state, "NOOP", "TERMINAL_STATE")


__all__ = [
    "CB5MPhase", "GateStatus", "ObservationQuality", "CB5MConfig",
    "CB5MState", "CB5MObservation", "CB5MTransition", "advance_cb5m_state",
]
