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
