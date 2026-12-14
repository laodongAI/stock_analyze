"""Pure exchange-session and trading-calendar policy."""
from __future__ import annotations

from datetime import date, datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo


EXCHANGE_TIMEZONE = ZoneInfo("Asia/Shanghai")


def exchange_local_datetime(now: datetime | None = None) -> datetime:
    current = now if now is not None else datetime.now(EXCHANGE_TIMEZONE)
    if current.tzinfo is None:
        return current.replace(tzinfo=EXCHANGE_TIMEZONE)
    return current.astimezone(EXCHANGE_TIMEZONE)


def is_trading_day(
    day: date, calendar_loaded: bool, holidays: set[str],
) -> bool:
    if day.weekday() >= 5:
        return False
    return not (calendar_loaded and day.isoformat() in holidays)


def is_trading_time(
    now: datetime | None, calendar_loaded: bool, holidays: set[str],
) -> bool:
    current = exchange_local_datetime(now)
    if not is_trading_day(current.date(), calendar_loaded, holidays):
        return False
    minute = current.hour * 100 + current.minute
    return (930 <= minute <= 1130) or (1300 <= minute <= 1500)


def in_opening_window(now: datetime | None = None) -> bool:
    current = exchange_local_datetime(now)
    minute = current.hour * 100 + current.minute
    return 930 <= minute < 945


def last_trading_day(
    now: datetime | None, calendar_loaded: bool, holidays: set[str],
) -> date:
    current = exchange_local_datetime(now)
    day = current.date()
    if not (
        is_trading_day(day, calendar_loaded, holidays)
        and current.time() >= dtime(15, 0)
    ):
        day -= timedelta(days=1)
    while not is_trading_day(day, calendar_loaded, holidays):
        day -= timedelta(days=1)
    return day


def build_holiday_dates(
    trade_dates: set[str], today: date | None = None,
) -> set[str]:
    end = (today or date.today()) + timedelta(days=400)
    holidays = set()
    day = date(2024, 1, 1)
    while day <= end:
        if day.weekday() < 5 and day.isoformat() not in trade_dates:
            holidays.add(day.isoformat())
        day += timedelta(days=1)
    return holidays


__all__ = [
    "EXCHANGE_TIMEZONE", "exchange_local_datetime", "is_trading_day",
    "is_trading_time", "in_opening_window", "last_trading_day",
    "build_holiday_dates",
]
