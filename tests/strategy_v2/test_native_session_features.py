from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from backend.strategy_v2.indicators import Bar
from backend.strategy_v2.application.native_session_features import derive_session_features
from backend.strategy_v2.application.native_price_features import NativePriceFeatureError

TZ = ZoneInfo("Asia/Shanghai")


def day(date, offset=0):
    rows = []
    for hour, minute, count in ((9, 35, 24), (13, 5, 24)):
        start = datetime(date.year, date.month, date.day, hour, minute, tzinfo=TZ)
        for i in range(count):
            stamp = start + timedelta(minutes=5*i)
            close = 100 + offset + i*.03
            if hour == 13 and i >= 18:
                close -= (i - 17) * .04
            rows.append(Bar(stamp, close-.02, close+.1, close-.1, close, 1000+i, True))
    return tuple(rows)


def test_session_features_derive_day_return_and_previous_day_time_patterns():
    previous = day(datetime(2026, 12, 11).date())
    current = day(datetime(2026, 12, 14).date(), offset=1)
    result = derive_session_features(
        bond_current_5m=current, bond_previous_5m=previous,
        as_of=datetime(2026, 12, 14, 15, 0, tzinfo=TZ),
        source="fixture", source_revision="r1", price_basis="raw",
    )
    assert result["day_ret"] == pytest.approx(current[-1].close / previous[-1].close - 1)
    assert 575 <= result["pd_low_mod"] <= 900
    assert 575 <= result["pd_high_mod"] <= 900
    assert result["__meta__"]["feature_validity"]["pd_pm_rebound_streak"] is False
    assert result["__meta__"]["feature_validity"]["pd_late_selloff_streak"] is False
    assert result["__meta__"]["warmup_complete"] is True
    assert result["__meta__"]["feature_warmup_complete"]["pd_pm_rebound_streak"] is True
    assert result["__meta__"]["feature_warmup_complete"]["pd_late_selloff_streak"] is True
    assert result["__meta__"]["semantic_status"] == "derived_conservative_not_yet_v1_parity"


def test_session_features_reject_overlapping_previous_day_and_current_day():
    current = day(datetime(2026, 12, 14).date())
    with pytest.raises(NativePriceFeatureError, match="previous_session_not_before_current"):
        derive_session_features(
            bond_current_5m=current, bond_previous_5m=current,
            as_of=datetime(2026, 12, 14, 15, 0, tzinfo=TZ),
            source="fixture", source_revision="r1", price_basis="raw",
        )


def test_prior_day_time_features_use_v1_minute_of_day_not_hhmm():
    previous = day(datetime(2026, 12, 11).date())
    current = day(datetime(2026, 12, 14).date(), offset=1)
    result = derive_session_features(
        bond_current_5m=current, bond_previous_5m=previous,
        as_of=datetime(2026, 12, 14, 15, 0, tzinfo=TZ),
        source="fixture", source_revision="r1", price_basis="raw",
    )
    assert result["pd_low_mod"] < 1440
    assert result["pd_high_mod"] < 1440
