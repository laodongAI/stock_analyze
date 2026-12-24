from __future__ import annotations

import pandas as pd
import pytest

from domains.market import bar_schedule


@pytest.mark.parametrize(
    ("period", "expected"),
    [(1, 241), (5, 48), (15, 16), (30, 8), (60, 4)],
)
def test_bar_schedule_preserves_a_share_session_bar_counts(period, expected):
    assert bar_schedule.bars_per_day(period) == expected
    assert len(bar_schedule.bar_grid("2026-12-14", period)) == expected


def test_bar_grid_keeps_existing_open_and_close_timestamp_convention():
    one_minute = bar_schedule.bar_grid("2026-12-14", 1)
    five_minute = bar_schedule.bar_grid("2026-12-14", 5)

    assert one_minute[0] == pd.Timestamp("2026-12-14 09:30")
    assert one_minute[-1] == pd.Timestamp("2026-12-14 15:00")
    assert five_minute[0] == pd.Timestamp("2026-12-14 09:35")
    assert five_minute[23] == pd.Timestamp("2026-12-14 11:30")
    assert five_minute[24] == pd.Timestamp("2026-12-14 13:05")
    assert five_minute[-1] == pd.Timestamp("2026-12-14 15:00")


def test_count_missing_bars_counts_currently_forming_bar_and_honors_cap():
    is_weekday = lambda day: day.weekday() < 5
    last = pd.Timestamp("2026-12-14 09:35")
    now = pd.Timestamp("2026-12-14 09:45")

    assert bar_schedule.count_missing_bars(last, 5, now, is_weekday) == 2
    assert bar_schedule.count_missing_bars(last, 5, now, is_weekday, cap=1) == 2


def test_initial_window_rounds_up_to_whole_trading_days():
    is_weekday = lambda day: day.weekday() < 5
    assert bar_schedule.initial_beg_date(
        5, 49, pd.Timestamp("2026-12-14 10:00"), is_weekday
    ) == "20261211"


def test_expected_last_bar_uses_injected_trading_calendar():
    last_trading_day = lambda _now: pd.Timestamp("2026-12-11").date()
    assert bar_schedule.expected_last_bar(
        15, pd.Timestamp("2026-12-14 10:00"), last_trading_day
    ) == pd.Timestamp("2026-12-11 15:00")

@pytest.mark.parametrize(
    ("bar_end", "as_of", "expected"),
    [
        ("2026-12-14 09:45", "2026-12-14 09:45", False),
        ("2026-12-14 09:45", "2026-12-14 09:45:01", True),
        ("2026-12-14 11:30", "2026-12-14 12:00", True),
        ("2026-12-14 13:15", "2026-12-14 12:30", False),
        ("2026-12-14 13:15", "2026-12-14 13:16", True),
        ("2026-12-14 09:46", "2026-12-14 10:00", False),
        ("2026-12-13 09:45", "2026-12-14 10:00", False),
    ],
)
def test_intraday_bar_completion_requires_valid_session_bar_end_and_elapsed_boundary(
    bar_end, as_of, expected,
):
    is_trading_day = lambda day: day.weekday() < 5 and day.isoformat() != "2026-12-13"
    assert bar_schedule.is_completed_intraday_bar(
        bar_end, 15, as_of, is_trading_day,
    ) is expected


def test_intraday_bar_completion_normalizes_timezone_aware_timestamps():
    assert bar_schedule.is_completed_intraday_bar(
        pd.Timestamp("2026-12-14 01:45", tz="UTC"),
        15,
        pd.Timestamp("2026-12-14 01:46", tz="UTC"),
        lambda _day: True,
    ) is True
