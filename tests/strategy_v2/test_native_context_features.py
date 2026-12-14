from datetime import datetime, timedelta, timezone

import pytest

from backend.strategy_v2.indicators import Bar
from backend.strategy_v2.application.native_context_features import (
    derive_index_context_features,
    derive_stock_context_features,
)
from backend.strategy_v2.application.native_price_features import NativePriceFeatureError


AS_OF = datetime(2026, 12, 14, 7, 30, tzinfo=timezone.utc)


def bars(count=120, *, start=AS_OF):
    result = []
    for i in range(count):
        stamp = start - timedelta(minutes=(count - i - 1) * 5)
        close = 100 + i * 0.08 + (i % 7) * 0.03
        result.append(Bar(stamp, close - .1, close + .3, close - .4, close, 1000 + i, True))
    return tuple(result)


def test_stock_context_derives_three_bar_return_and_15m_macd_with_provenance():
    result = derive_stock_context_features(
        stock_5m_bars=bars(), as_of=AS_OF, source="test",
        source_revision="r1", price_basis="raw",
    )
    assert result["stk_ret3"] == pytest.approx(bars()[-1].close / bars()[-4].close - 1)
    assert isinstance(result["stk_hist15"], float)
    assert result["__meta__"]["feature_validity"]["stk_hist15"]
    assert result["__meta__"]["feature_provenance"]["stk_hist15"]["asset_type"] == "stock"


def test_index_context_marks_volume_dependent_event_invalid_without_trusted_volume():
    result = derive_index_context_features(
        index_5m_bars=bars(), as_of=AS_OF, source="test",
        source_revision="r1", price_basis="raw", volume_trusted=False,
    )
    assert result["idx_vr15"] is None
    assert result["idx_enter_red_vol"] is False
    assert result["__meta__"]["feature_validity"]["idx_vr15"] is False


def test_index_context_requires_trusted_volume_flag_and_warmup():
    with pytest.raises(NativePriceFeatureError, match="index_15m_macd_warmup_incomplete"):
        derive_index_context_features(
            index_5m_bars=bars(30), as_of=AS_OF, source="test",
            source_revision="r1", price_basis="raw", volume_trusted=True,
        )


def test_context_rejects_future_and_forming_bars():
    future = bars(start=AS_OF + timedelta(minutes=1))
    with pytest.raises(NativePriceFeatureError, match="future_bar"):
        derive_stock_context_features(
            stock_5m_bars=future, as_of=AS_OF, source="test",
            source_revision="r1", price_basis="raw",
        )
    forming = list(bars())
    last = forming[-1]
    forming[-1] = Bar(last.timestamp, last.open, last.high, last.low, last.close, last.volume, False)
    with pytest.raises(NativePriceFeatureError, match="forming_bar_not_supported"):
        derive_stock_context_features(
            stock_5m_bars=forming, as_of=AS_OF, source="test",
            source_revision="r1", price_basis="raw",
        )
