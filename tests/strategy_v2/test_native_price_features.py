from datetime import datetime, timedelta, timezone

import pytest

from backend.strategy_v2.indicators import Bar
from backend.strategy_v2.application.native_price_features import (
    NativePriceFeatureError,
    derive_price_structure_features,
)


AS_OF = datetime(2026, 12, 14, 10, 30, tzinfo=timezone.utc)


def make_bars(count, minutes, *, start=AS_OF, closed=True):
    rows = []
    for index in range(count):
        close_time = start - timedelta(minutes=(count - index - 1) * minutes)
        close = 100.0 + index
        rows.append(Bar(
            timestamp=close_time,
            open=close - 0.5,
            high=close + 1.0,
            low=close - 1.0,
            close=close,
            volume=1000.0,
            is_closed=closed,
        ))
    return tuple(rows)


def derive(five=None, fifteen=None, **kwargs):
    return derive_price_structure_features(
        bond_5m_bars=five or make_bars(3, 5),
        bond_15m_bars=fifteen or make_bars(25, 15),
        as_of=AS_OF,
        source="unit-test",
        source_revision="rev-1",
        price_basis="raw",
        **kwargs,
    )


def test_derives_ohlc_returns_moving_averages_and_prior_resistance():
    rows15 = list(make_bars(25, 15))
    rows15[-1] = Bar(
        timestamp=rows15[-1].timestamp,
        open=124.0, high=999.0, low=123.0, close=125.0,
        volume=1000.0, is_closed=True,
    )
    result = derive(fifteen=rows15)
    assert result["c15_close"] == 125.0
    assert result["c15_close_prev"] == 123.0
    assert result["c15_ret"] == pytest.approx(125 / 124 - 1)
    assert result["c15_mid"] == 124.5
    assert result["c15_breakout_high"] < 999.0
    assert result["c15_low_prev"] == 122.0
    assert result["open"] == 101.5
    assert result["prev_close5"] == 101.0
    assert result["__meta__"]["closed_bar"] is True
    assert result["__meta__"]["feature_validity"]["c15_ma20"] is True


def test_rejects_forming_bar_in_either_timeframe():
    with pytest.raises(NativePriceFeatureError, match="forming_bar_not_supported"):
        derive(five=make_bars(3, 5, closed=False))


def test_rejects_future_bars():
    future = make_bars(25, 15, start=AS_OF + timedelta(minutes=1))
    with pytest.raises(NativePriceFeatureError, match="future_bar"):
        derive(fifteen=future)


def test_rejects_stale_latest_bars():
    stale_five = make_bars(3, 5, start=AS_OF - timedelta(minutes=20))
    with pytest.raises(NativePriceFeatureError, match="5m_latest_bar_stale"):
        derive(five=stale_five)


def test_rejects_insufficient_15m_history_for_ma20_and_breakout():
    with pytest.raises(NativePriceFeatureError, match="warmup_incomplete"):
        derive(fifteen=make_bars(10, 15))


def test_rejects_timezone_naive_as_of():
    with pytest.raises(NativePriceFeatureError, match="as_of_timezone_missing"):
        derive_price_structure_features(
            bond_5m_bars=make_bars(3, 5),
            bond_15m_bars=make_bars(25, 15),
            as_of=datetime(2026, 12, 14, 10, 30),
            source="test", source_revision="rev", price_basis="raw",
        )


def test_uses_v1_same_clock_slot_median_volume_ratio_and_quality():
    rows15 = list(make_bars(25, 15))
    rows15[-1] = Bar(
        timestamp=rows15[-1].timestamp,
        open=123.5, high=126.0, low=123.0, close=125.0,
        volume=2000.0, is_closed=True,
    )
    result = derive(fifteen=rows15, volume_trusted=True)
    assert result["c15_vr"] == pytest.approx(2.0)
    assert result["c15_vr_prev"] == pytest.approx(1.0)
    assert result["__meta__"]["feature_validity"]["c15_vr"] is True
    assert result["vr5"] is None
    assert result["__meta__"]["feature_validity"]["vr5"] is False


def test_volume_ratio_fails_closed_without_trusted_volume_metadata():
    result = derive()
    assert result["c15_vr"] is None
    assert result["vr5"] is None
    assert result["__meta__"]["feature_validity"]["c15_vr"] is False


def test_aggregates_completed_15m_bars_with_v1_bucket_end_convention():
    from zoneinfo import ZoneInfo
    from backend.strategy_v2.application.native_price_features import aggregate_completed_15m_from_5m

    tz = ZoneInfo("Asia/Shanghai")
    rows = []
    for index, stamp in enumerate((
        datetime(2026, 12, 14, 9, 35, tzinfo=tz),
        datetime(2026, 12, 14, 9, 40, tzinfo=tz),
        datetime(2026, 12, 14, 9, 45, tzinfo=tz),
        datetime(2026, 12, 14, 9, 50, tzinfo=tz),
        datetime(2026, 12, 14, 9, 55, tzinfo=tz),
        datetime(2026, 12, 14, 10, 0, tzinfo=tz),
    )):
        close = 100.0 + index
        rows.append(Bar(stamp, close - 0.5, close + 1, close - 1,
                        close, 100.0, True))
    result = aggregate_completed_15m_from_5m(rows, as_of=rows[-1].timestamp)
    assert len(result) == 2
    assert result[0].timestamp == datetime(2026, 12, 14, 9, 45, tzinfo=tz)
    assert result[0].open == 99.5
    assert result[0].close == 102.0
    assert result[0].volume == 300.0
    assert result[1].timestamp == datetime(2026, 12, 14, 10, 0, tzinfo=tz)
