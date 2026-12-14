from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from backend.strategy_v2.indicators import Bar
from backend.strategy_v2.application.native_selection_features import derive_v1_selection_features
from stock_analysis.strategy_set_rules import build_decision_frame

TZ = ZoneInfo("Asia/Shanghai")
AS_OF = datetime(2026, 12, 14, 15, 0, tzinfo=TZ)


def make_history(days=12):
    result = []
    date = datetime(2026, 11, 25, tzinfo=TZ).date()
    for _ in range(days):
        while date.weekday() >= 5:
            date += timedelta(days=1)
        for hour, minute, count in ((9, 35, 24), (13, 5, 24)):
            start = datetime(date.year, date.month, date.day, hour, minute, tzinfo=TZ)
            for i in range(count):
                index = len(result)
                close = 100 + index*.015 + 1.1*__import__("math").sin(index/37)
                result.append(Bar(start + timedelta(minutes=5*i), close-.02,
                                  close+.12, close-.12, close, 1000+index, True))
        date += timedelta(days=1)
    return tuple(item for item in result if item.timestamp <= AS_OF)


def test_selection_factors_match_v1_decision_frame_golden_vector():
    bars = make_history()
    frame = pd.DataFrame([{
        "datetime": item.timestamp, "open": item.open, "high": item.high,
        "low": item.low, "close": item.close, "volume": item.volume,
    } for item in bars])
    expected = build_decision_frame(frame).iloc[-1]
    actual = derive_v1_selection_features(
        bond_5m_bars=bars, as_of=AS_OF, source="fixture",
        source_revision="r1", price_basis="raw",
    )
    assert actual["sel_amount5"] == pytest.approx(float(expected["sel_amount5"]), rel=1e-10)
    assert actual["sel_above_ratio"] == pytest.approx(float(expected["sel_above_ratio"]), rel=1e-10)
    assert actual["sel_hist_days"] == pytest.approx(float(expected["sel_hist_days"]))


def test_selection_factor_provenance_separates_daily_and_15m_sources():
    result = derive_v1_selection_features(
        bond_5m_bars=make_history(), as_of=AS_OF, source="fixture",
        source_revision="r1", price_basis="raw",
    )
    assert result["__meta__"]["feature_provenance"]["sel_amount5"]["timeframe"] == "1d"
    assert result["__meta__"]["feature_provenance"]["sel_above_ratio"]["timeframe"] == "15m"
