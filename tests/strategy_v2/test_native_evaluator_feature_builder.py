from datetime import datetime, timedelta, timezone

import pytest

from backend.strategy_v2.application.native_evaluator_feature_builder import (
    build_direct_evaluator_feature_view,
)
from backend.strategy_v2.application.native_market_feature_provider import NativeMarketFeatureProvider
from backend.strategy_v2.indicators import Bar, IndicatorRequest


AS_OF = datetime(2026, 12, 14, 10, 30, tzinfo=timezone.utc)


class FakeMarketData:
    def indicator_request(self, *, asset, code, timeframe, as_of, limit):
        minutes = {"5m": 5, "15m": 15, "30m": 30, "1d": 1440}[timeframe]
        bars = []
        for index in range(40):
            stamp = as_of - timedelta(minutes=(39 - index) * minutes + 2)
            close = 100.0 + index
            bars.append(Bar(stamp, close - 0.2, close + 0.5, close - 0.5,
                            close, 1000.0 + index, True))
        return IndicatorRequest(
            symbol=code, market="CB" if asset == "bond" else "CN",
            timeframe=timeframe, bars=tuple(bars), as_of=as_of,
            source="fake-v1-read-only",
            source_revision=f"{asset}-{code}-{timeframe}-rev1",
            price_basis="raw",
        )


def test_builds_direct_multi_asset_evaluator_view_with_provenance():
    provider = NativeMarketFeatureProvider(FakeMarketData())
    result = build_direct_evaluator_feature_view(
        provider,
        symbols={"bond": "123001", "index": "399006"},
        required_keys=["hist", "hist_prev5", "idx_hist5"],
        as_of=AS_OF,
        max_age={
            "5m": timedelta(minutes=8),
            "15m": timedelta(minutes=20),
            "30m": timedelta(minutes=40),
            "1d": timedelta(days=4),
        },
    )
    assert result["hist"] is not None
    assert result["hist_prev5"] is not None
    assert result["idx_hist5"] is not None
    assert result["__meta__"]["feature_validity"]["hist"] is True
    assert result["__meta__"]["feature_provenance"]["idx_hist5"]["asset_type"] == "index"
    assert set(result["__meta__"]["timeframes"]) == {"5m", "15m", "30m", "1d"}


def test_direct_evaluator_view_refuses_pending_context_features():
    provider = NativeMarketFeatureProvider(FakeMarketData())
    with pytest.raises(ValueError, match="native_feature_mapping_not_ready:idx_regime15"):
        build_direct_evaluator_feature_view(
            provider,
            symbols={"bond": "123001", "index": "399006"},
            required_keys=["hist", "idx_regime15"],
            as_of=AS_OF,
        )
