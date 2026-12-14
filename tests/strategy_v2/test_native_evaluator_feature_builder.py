from datetime import datetime, timedelta, timezone

import pytest

from backend.strategy_v2.application.native_evaluator_feature_builder import (
    build_direct_evaluator_feature_view,
)
from backend.strategy_v2.application.native_market_feature_provider import NativeMarketFeatureProvider
from backend.strategy_v2.application.multi_timeframe_features import FeatureAssemblyError
from tests.strategy_v2.test_native_market_feature_provider import AS_OF, FakeMarketData


def test_builds_direct_multi_asset_evaluator_view_with_provenance():
    provider = NativeMarketFeatureProvider(FakeMarketData())
    result = build_direct_evaluator_feature_view(
        provider,
        symbols={"bond": "123001", "index": "399006"},
        required_keys=["j15l", "hist", "idx_hist5"],
        as_of=AS_OF,
        max_age={
            "5m": timedelta(minutes=8),
            "15m": timedelta(minutes=20),
            "30m": timedelta(minutes=40),
            "1d": timedelta(days=4),
        },
    )
    assert result["j15l"] is not None
    assert result["hist"] is not None
    assert result["idx_hist5"] is not None
    assert result["__meta__"]["feature_validity"]["j15l"] is True
    assert result["__meta__"]["feature_provenance"]["idx_hist5"]["asset_type"] == "index"
    assert set(result["__meta__"]["timeframes"]) == {"5m", "15m", "30m", "1d"}


def test_direct_evaluator_view_refuses_pending_context_features():
    provider = NativeMarketFeatureProvider(FakeMarketData())
    with pytest.raises(ValueError, match="native_feature_mapping_not_ready:idx_regime15"):
        build_direct_evaluator_feature_view(
            provider,
            symbols={"bond": "123001", "index": "399006"},
            required_keys=["j15l", "idx_regime15"],
            as_of=AS_OF,
        )
