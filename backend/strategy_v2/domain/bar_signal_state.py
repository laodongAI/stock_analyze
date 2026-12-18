"""Deterministic consecutive-completed-Bar confirmation and cooldown state machine."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal


Truth = bool | None


@dataclass(frozen=True, slots=True)
class BarSignalState:
    strategy_id: str
    strategy_version: int
    symbol: str
    timeframe: str
    signal_key: str
    consecutive_true_bars: int = 0
    cooldown_remaining_bars: int = 0
    last_bar_timestamp: datetime | None = None
    last_bar_index: int | None = None
    last_truth: Truth = None
    scope_id: str = "default"

    def __post_init__(self) -> None:
        if not all(isinstance(value, str) and value.strip() for value in (
            self.strategy_id, self.symbol, self.timeframe, self.signal_key, self.scope_id,
        )):
            raise ValueError("scope_id/strategy_id/symbol/timeframe/signal_key are required")
        if not isinstance(self.strategy_version, int) or isinstance(self.strategy_version, bool) or self.strategy_version < 1:
            raise ValueError("strategy_version must be a positive integer")
        for name, value in (("consecutive_true_bars", self.consecutive_true_bars),
                            ("cooldown_remaining_bars", self.cooldown_remaining_bars)):
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if self.last_bar_index is not None and (
            not isinstance(self.last_bar_index, int) or isinstance(self.last_bar_index, bool)
            or self.last_bar_index < 0
        ):
            raise ValueError("last_bar_index must be a non-negative integer")
        if self.last_truth is not True and self.last_truth is not False and self.last_truth is not None:
            raise ValueError("last_truth must be TRUE, FALSE or UNKNOWN")
        if self.last_bar_timestamp is not None and (
            self.last_bar_timestamp.tzinfo is None or self.last_bar_timestamp.utcoffset() is None
        ):
            raise ValueError("last_bar_timestamp must be timezone-aware")


@dataclass(frozen=True, slots=True)
class BarSignalTransition:
    state: BarSignalState
    triggered: bool
    reason: str


def advance_bar_signal_state(
    state: BarSignalState,
    *,
    bar_timestamp: datetime,
    bar_index: int,
    truth: Truth,
    confirm_bars: int,
    cooldown_bars: int,
) -> BarSignalTransition:
    """Advance exactly once per completed bar index; gaps reset confirmation.

    bar_index is a stable, monotonically increasing index from the replay/live
    bar stream, not elapsed wall-clock time. This avoids treating lunch breaks
    as missing bars. Callers must not pass forming bars.
    """
    if bar_timestamp.tzinfo is None or bar_timestamp.utcoffset() is None:
        raise ValueError("bar_timestamp must be timezone-aware")
    if not isinstance(bar_index, int) or isinstance(bar_index, bool) or bar_index < 0:
        raise ValueError("bar_index must be a non-negative integer")
    if truth is not True and truth is not False and truth is not None:
        raise ValueError("truth must be TRUE, FALSE or UNKNOWN")
    for name, value in (("confirm_bars", confirm_bars), ("cooldown_bars", cooldown_bars)):
        if not isinstance(value, int) or isinstance(value, bool) or value < (1 if name == "confirm_bars" else 0) or value > 10000:
            raise ValueError(f"invalid {name}")
    if state.last_bar_timestamp is not None:
        if bar_timestamp <= state.last_bar_timestamp:
            reason = "duplicate_bar" if bar_timestamp == state.last_bar_timestamp else "out_of_order_bar"
            return BarSignalTransition(state, False, reason)
        if state.last_bar_index is not None and bar_index <= state.last_bar_index:
            return BarSignalTransition(state, False, "bar_index_not_increasing")

    gap = state.last_bar_index is not None and bar_index != state.last_bar_index + 1
    count = 0 if gap else state.consecutive_true_bars
    was_cooling = state.cooldown_remaining_bars > 0
    remaining = max(0, state.cooldown_remaining_bars - 1)
    triggered = False
    if was_cooling:
        count = 0
        reason = "cooldown"
    elif truth is True:
        count += 1
        if count >= confirm_bars:
            triggered = True
            count = 0
            remaining = cooldown_bars
            reason = "confirmed"
        else:
            reason = "confirming"
    else:
        count = 0
        reason = "unknown_resets_confirmation" if truth is None else "condition_false"

    next_state = replace(
        state, consecutive_true_bars=count,
        cooldown_remaining_bars=remaining,
        last_bar_timestamp=bar_timestamp,
        last_bar_index=bar_index,
        last_truth=truth,
    )
    return BarSignalTransition(next_state, triggered, reason)


__all__ = ["BarSignalState", "BarSignalTransition", "advance_bar_signal_state"]
