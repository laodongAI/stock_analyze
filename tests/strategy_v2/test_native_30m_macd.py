from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from backend.strategy_v2.indicators import Bar
from backend.strategy_v2.application.native_30m_macd import (
    aggregate_completed_30m_from_5m,
    derive_30m_macd_exit_features,
)
from backend.strategy_v2.application.native_price_features import NativePriceFeatureError

TZ = ZoneInfo("Asia/Shanghai")
AS_OF = datetime(2026, 12, 14, 15, 0, tzinfo=TZ)


def make_bars(days=31, forming=False):
    result = []
    base = datetime(2026, 11, 2, 9, 35, tzinfo=TZ)
    for day in range(days):
        date = (base + timedelta(days=day + (day // 5) * 2)).date()
        stamps = []
        for hour, minute, count in ((9, 35, 24), (13, 5, 24)):
            start = datetime.combine(date, datetime.min.time(), tzinfo=TZ).replace(hour=hour, minute=minute)
            stamps.extend(start + timedelta(minutes=5*i) for i in range(count))
        for stamp in stamps:
            idx = len(result)
            close = 100 + idx * .02 + 1.8 * __import__("math").sin(idx / 31)
            result.append(Bar(stamp, close-.05, close+.2, close-.2, close, 1000+idx,
                              not (forming and day == days-1 and stamp == stamps[-1])))
    return tuple(result)


def test_30m_aggregation_only_keeps_six_bar_completed_buckets():
    data = make_bars()
    result = aggregate_completed_30m_from_5m(data, as_of=AS_OF)
    assert result
    assert all(item.is_closed for item in result)
    assert all(item.timestamp <= AS_OF for item in result)
    assert all(item.timestamp.minute in (0, 30) for item in result)


def test_30m_macd_exposes_cross_hist_weakening_and_provenance():
    result = derive_30m_macd_exit_features(
        bond_5m_bars=make_bars(), as_of=AS_OF, source="fixture",
        source_revision="r1", price_basis="raw",
    )
    assert result["__meta__"]["timeframe"] == "30m"
    assert result["__meta__"]["feature_validity"]["trend_dead_cross30"]
    assert isinstance(result["dif30"], float)
    assert isinstance(result["trend_hist_weakening30"], bool)


def test_30m_macd_blocks_insufficient_history_and_untrusted_forming_bar():
    with pytest.raises(NativePriceFeatureError, match="30m_macd_warmup_incomplete"):
        derive_30m_macd_exit_features(
            bond_5m_bars=make_bars(days=2), as_of=AS_OF, source="fixture",
            source_revision="r1", price_basis="raw",
        )
    data = list(make_bars())
    last = data[-1]
    data[-1] = Bar(last.timestamp, last.open, last.high, last.low, last.close, last.volume, False)
    with pytest.raises(NativePriceFeatureError, match="forming_bar_not_supported"):
        derive_30m_macd_exit_features(
            bond_5m_bars=data, as_of=AS_OF, source="fixture",
            source_revision="r1", price_basis="raw",
        )


def test_30m_macd_matches_v1_pandas_ema_golden_vector():
    import pandas as pd
    data = make_bars()
    bars30 = aggregate_completed_30m_from_5m(data, as_of=AS_OF)
    close = pd.Series([item.close for item in bars30], dtype="float64")
    fast = close.ewm(span=12, adjust=False, min_periods=12).mean()
    slow = close.ewm(span=26, adjust=False, min_periods=26).mean()
    expected_dif = fast - slow
    expected_dea = expected_dif.ewm(span=9, adjust=False, min_periods=9).mean()
    expected_hist = 2 * (expected_dif - expected_dea)
    result = derive_30m_macd_exit_features(
        bond_5m_bars=data, as_of=AS_OF, source="fixture",
        source_revision="r1", price_basis="raw",
    )
    assert result["dif30"] == pytest.approx(float(expected_dif.iloc[-1]), rel=1e-10, abs=1e-10)
    assert result["dea30"] == pytest.approx(float(expected_dea.iloc[-1]), rel=1e-10, abs=1e-10)
    assert result["hist30"] == pytest.approx(float(expected_hist.iloc[-1]), rel=1e-10, abs=1e-10)
