from __future__ import annotations

from datetime import date, datetime, timezone

from domains.market.trading_calendar import (
    build_holiday_dates,
    exchange_local_datetime,
    in_opening_window,
    is_trading_day,
    is_trading_time,
    last_trading_day,
)


def test_exchange_datetime_normalizes_aware_and_naive_values():
    naive = exchange_local_datetime(datetime(2026, 12, 14, 9, 30))
    aware = exchange_local_datetime(datetime(2026, 12, 14, 1, 30, tzinfo=timezone.utc))
    assert naive.hour == 9 and naive.minute == 30
    assert aware.hour == 9 and aware.minute == 30
    assert str(aware.tzinfo) == "Asia/Shanghai"


def test_calendar_policy_handles_weekends_holidays_and_failed_calendar_fallback():
    holidays = {"2026-10-01"}
    assert is_trading_day(date(2026, 10, 1), True, holidays) is False
    assert is_trading_day(date(2026, 10, 1), False, set()) is True
    assert is_trading_day(date(2026, 10, 3), False, set()) is False
    assert is_trading_time(datetime(2026, 10, 1, 10, 0), True, holidays) is False
    assert is_trading_time(datetime(2026, 10, 5, 10, 0), True, holidays) is True


def test_last_trading_day_and_opening_window_preserve_exchange_session_rules():
    holidays = {"2026-10-01", "2026-10-02"}
    assert last_trading_day(
        datetime(2026, 10, 3, 12, 0), True, holidays,
    ) == date(2026, 9, 30)
    assert in_opening_window(datetime(2026, 10, 5, 9, 30)) is True
    assert in_opening_window(datetime(2026, 10, 5, 9, 45)) is False


def test_holiday_builder_only_marks_weekdays_missing_from_exchange_calendar():
    holidays = build_holiday_dates(
        {"2026-12-14", "2026-12-15"},
        today=date(2026, 12, 14),
    )
    assert "2026-12-14" not in holidays
    assert "2026-12-15" not in holidays
    assert "2026-12-16" in holidays
    assert "2026-12-19" not in holidays
