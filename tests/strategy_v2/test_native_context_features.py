from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from backend.strategy_v2.indicators import Bar
from backend.strategy_v2.application.native_context_features import (
    derive_index_context_features,
    derive_stock_context_features,
)
from backend.strategy_v2.application.native_price_features import NativePriceFeatureError


TZ = ZoneInfo("Asia/Shanghai")
AS_OF = datetime(2026, 12, 14, 15, 0, tzinfo=TZ)


def bars(days=3, *, forming=False):
    result = []
    for day in range(days):
        date = (datetime(2026, 12, 10, tzinfo=TZ) + timedelta(days=(0, 1, 4)[day])).date()
        stamps = []
        for hour, minute in ((9, 35), (13, 5)):
            start = datetime.combine(date, datetime.min.time(), tzinfo=TZ).replace(hour=hour, minute=minute)
            count = 24 if hour == 9 else 24
            stamps.extend(start + timedelta(minutes=5 * i) for i in range(count))
        for stamp in stamps:
            i = len(result)
            close = 100 + i * 0.08 + (i % 7) * 0.03
            result.append(Bar(stamp, close - .1, close + .3, close - .4, close, 1000 + i,
                              not (forming and day == days - 1 and stamp == stamps[-1])))
    return tuple(result)


def test_stock_context_derives_three_bar_return_and_15m_macd_with_provenance():
    data = bars()
    result = derive_stock_context_features(
        stock_5m_bars=data, as_of=AS_OF, source="test",
        source_revision="r1", price_basis="raw",
    )
    assert result["stk_ret3"] == pytest.approx(data[-1].close / data[-4].close - 1)
    assert isinstance(result["stk_hist15"], float)
    assert result["__meta__"]["feature_validity"]["stk_hist15"]
    assert result["__meta__"]["feature_provenance"]["stk_hist15"]["asset_type"] == "stock"
    assert result["__meta__"]["feature_provenance"]["stk_hist15"]["timeframe"] == "15m"


def test_index_context_volume_dependent_event_is_unavailable_without_trusted_volume():
    result = derive_index_context_features(
        index_5m_bars=bars(), as_of=AS_OF, source="test",
        source_revision="r1", price_basis="raw", volume_trusted=False,
    )
    assert result["idx_vr15"] is None
    assert result["idx_enter_red_vol"] is None
    assert result["__meta__"]["feature_validity"]["idx_vr15"] is False
    assert result["__meta__"]["feature_validity"]["idx_enter_red_vol"] is False
    assert result["__meta__"]["feature_warmup_complete"]["idx_vr15"] is False


def test_index_context_requires_sufficient_15m_history():
    with pytest.raises(NativePriceFeatureError, match="index_15m_macd_warmup_incomplete"):
        derive_index_context_features(
            index_5m_bars=bars(days=1), as_of=AS_OF, source="test",
            source_revision="r1", price_basis="raw", volume_trusted=True,
        )


def test_context_rejects_future_and_forming_bars():
    future = list(bars())
    last = future[-1]
    future[-1] = Bar(last.timestamp + timedelta(minutes=5), last.open, last.high, last.low, last.close, last.volume, True)
    with pytest.raises(NativePriceFeatureError, match="future_bar"):
        derive_stock_context_features(
            stock_5m_bars=future, as_of=AS_OF, source="test",
            source_revision="r1", price_basis="raw",
        )
    forming = bars(forming=True)
    with pytest.raises(NativePriceFeatureError, match="forming_bar_not_supported"):
        derive_stock_context_features(
            stock_5m_bars=forming, as_of=AS_OF, source="test",
            source_revision="r1", price_basis="raw",
        )


def test_stock_and_index_context_match_v1_decision_frame_golden_vector():
    import pandas as pd
    from stock_analysis.strategy_set_rules import build_decision_frame

    data = bars()
    def frame(rows):
        return pd.DataFrame([{
            "datetime": item.timestamp, "open": item.open, "high": item.high,
            "low": item.low, "close": item.close, "volume": item.volume,
        } for item in rows])
    expected = build_decision_frame(frame(data), stock_5m=frame(data), index_5m=frame(data)).iloc[-1]
    stock = derive_stock_context_features(
        stock_5m_bars=data, as_of=AS_OF, source="test",
        source_revision="r1", price_basis="raw",
    )
    index = derive_index_context_features(
        index_5m_bars=data, as_of=AS_OF, source="test",
        source_revision="r1", price_basis="raw", volume_trusted=True,
    )
    assert stock["stk_hist15"] == pytest.approx(float(expected["stk_hist15"]), rel=1e-10, abs=1e-10)
    assert index["idx_hist15"] == pytest.approx(float(expected["idx_hist15"]), rel=1e-10, abs=1e-10)
    assert index["idx_regime15"] == expected["idx_regime15"]
    assert index["idx_vr15"] == pytest.approx(float(expected["idx_vr15"]), rel=1e-10, abs=1e-10)
    assert index["idx_enter_red_vol"] == pytest.approx(float(expected["idx_enter_red_vol"]))
