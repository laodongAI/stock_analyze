from datetime import datetime, timedelta, timezone

import pytest

from stock_analysis.paper_execution import (
    calculate_bar_fill, validate_bond_price_band, validate_next_completed_bar,
)


META = {
    "volume_source": "eastmoney_push2his",
    "volume_unit": "手",
    "volume_mode": "per_bar",
    "volume_period": "1",
}


def _bar(**changes):
    result = {
        "datetime": "2026-12-03 10:01:00",
        "open": 100.0, "high": 101.0, "low": 99.0,
        "close": 100.5, "volume": 100.0, **META,
    }
    result.update(changes)
    return result


def test_validate_next_completed_bar_requires_later_completed_bar_and_session():
    signal = datetime(2026, 12, 3, 2, 0, tzinfo=timezone.utc)
    bar = datetime(2026, 12, 3, 2, 1, tzinfo=timezone.utc)
    not_completed = validate_next_completed_bar(
        bar, signal, bar + timedelta(seconds=30), 1)
    assert not_completed["eligible"] is False
    completed = validate_next_completed_bar(
        bar, signal, bar + timedelta(minutes=1), 1)
    assert completed["eligible"] is True


def test_validate_bond_price_band_rejects_listing_day_and_limit_touch():
    listing_day = validate_bond_price_band(
        _bar(), "2026-12-03T10:01:00+08:00", 100, "2026-12-03", "active")
    assert listing_day["eligible"] is False
    limit_bar = _bar(open=120.0, high=120.0, low=119.9)
    limit = validate_bond_price_band(
        limit_bar, "2026-12-03T10:01:00+08:00", 100, "2024-01-01", "active")
    assert limit["eligible"] is False


def test_calculate_bar_fill_applies_volume_participation_fee_and_slippage():
    fill = calculate_bar_fill(
        _bar(), 100, side="BUY", max_participation=0.05,
        commission=0.0005, min_commission=0.01, slippage=0.001,
    )
    assert fill["eligible"] is True
    assert fill["quantity"] == 50
    assert fill["price"] == pytest.approx(100.1)
    assert fill["fee"] == pytest.approx(2.5025)


def test_calculate_bar_fill_fails_closed_for_unknown_volume_metadata():
    fill = calculate_bar_fill(_bar(volume_source=None), 100)
    assert fill["eligible"] is False
    assert "成交量口径不可信" in fill["reason"]
