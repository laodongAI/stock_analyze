"""Pure trading-session bar schedule policies.

This module deliberately knows nothing about persistence or a market-data provider.
Trading-day decisions are supplied by the application/infrastructure boundary.
"""
from __future__ import annotations

from collections.abc import Callable
import pandas as pd

_AM_OPEN = 9 * 60 + 30
_PM_OPEN = 13 * 60
_SESSION_MINUTES = 120


def bar_grid(day, period_min: int) -> list[pd.Timestamp]:
    """Return EastMoney-aligned bar-end timestamps for one trading day."""
    day = pd.Timestamp(day).normalize()
    period = int(period_min)
    count = _SESSION_MINUTES // period
    result = []
    for base, first in ((_AM_OPEN, 0 if period == 1 else 1), (_PM_OPEN, 1)):
        result.extend(day + pd.Timedelta(minutes=base + index * period)
                      for index in range(first, count + 1))
    return result


def bars_per_day(period_min: int) -> int:
    """Return the established number of bars in one A-share trading day."""
    period = int(period_min)
    count = _SESSION_MINUTES // period
    return (count + 1 if period == 1 else count) + count


def expected_last_bar(period_min: int, now=None,
                      last_trading_day: Callable | None = None) -> pd.Timestamp:
    """Return the last fully closed trading-session bar (15:00 of last trading day)."""
    if last_trading_day is None:
        raise ValueError("last_trading_day callback is required")
    current = pd.Timestamp(now) if now is not None else pd.Timestamp.now()
    return (pd.Timestamp(last_trading_day(current.to_pydatetime()))
            + pd.Timedelta(hours=15))



def is_completed_intraday_bar(
    bar_end, period_min: int, as_of=None,
    is_trading_day: Callable | None = None,
) -> bool:
    """Conservatively determine completion from exchange time and bar-end schedule.

    A timestamp must be an expected session bar end on a trading day, and the
    evaluation clock must be strictly later than that boundary. Unknown or
    malformed timestamps are not treated as completed.
    """
    if is_trading_day is None:
        raise ValueError("is_trading_day callback is required")
    try:
        end = pd.Timestamp(bar_end)
        current = pd.Timestamp(as_of) if as_of is not None else pd.Timestamp.now(
            tz="Asia/Shanghai"
        )
        if pd.isna(end) or pd.isna(current):
            return False
        if end.tzinfo is None:
            end = end.tz_localize("Asia/Shanghai")
        else:
            end = end.tz_convert("Asia/Shanghai")
        if current.tzinfo is None:
            current = current.tz_localize("Asia/Shanghai")
        else:
            current = current.tz_convert("Asia/Shanghai")
        if not is_trading_day(end.date()):
            return False
        expected = bar_grid(end.tz_localize(None).normalize(), int(period_min))
        if end.tz_localize(None) not in expected:
            return False
        return current > end
    except (TypeError, ValueError, OverflowError):
        return False


def count_missing_bars(last_dt, period_min: int, now=None,
                       is_trading_day: Callable | None = None,
                       cap: int | None = None) -> int:
    """Count expected bar ends after last_dt, including the currently forming bar."""
    if is_trading_day is None:
        raise ValueError("is_trading_day callback is required")
    current = pd.Timestamp(now) if now is not None else pd.Timestamp.now()
    last = pd.Timestamp(last_dt)
    if current <= last:
        return 0
    delta = pd.Timedelta(minutes=int(period_min))
    count = 0
    day = last.normalize()
    while day <= current.normalize():
        if is_trading_day(day.date()):
            for end in bar_grid(day, period_min):
                if end > last and end - delta <= current:
                    count += 1
                    if cap is not None and count > cap:
                        return count
        day += pd.Timedelta(days=1)
    return count


def initial_beg_date(period_min: int, initial_bars: int, now=None,
                     is_trading_day: Callable | None = None) -> str:
    """Return the earliest whole-day fetch window covering initial_bars."""
    if is_trading_day is None:
        raise ValueError("is_trading_day callback is required")
    current = pd.Timestamp(now) if now is not None else pd.Timestamp.now()
    need = max(1, -(-int(initial_bars) // bars_per_day(period_min)))
    day = current.normalize()
    found = 0
    while True:
        if is_trading_day(day.date()):
            found += 1
            if found >= need:
                return day.strftime("%Y%m%d")
        day -= pd.Timedelta(days=1)


__all__ = [
    "bar_grid", "bars_per_day", "expected_last_bar", "is_completed_intraday_bar",
    "count_missing_bars", "initial_beg_date",
]
