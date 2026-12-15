"""Structural contract checks for the registered market-data providers."""
from __future__ import annotations

import pytest

from application.ports.market_data import MarketDataProvider
from infrastructure.market_data.providers.registry import (
    get_market_data_provider,
    list_market_data_providers,
)


@pytest.mark.parametrize("name", ("eastmoney", "sina", "tencent"))
def test_registered_provider_exposes_the_complete_application_contract(name):
    provider = get_market_data_provider(name)
    assert isinstance(provider, MarketDataProvider)
    for method in (
        "stock_symbol", "bond_symbol", "kline", "minute_window", "daily",
        "quotes", "stock_quotes", "bond_quotes", "index_quotes",
    ):
        assert callable(getattr(provider, method))


def test_provider_registry_keeps_all_three_fallback_adapters():
    assert list_market_data_providers() == ("eastmoney", "sina", "tencent")


@pytest.mark.parametrize(
    ("asset", "symbol", "sina_raw_volume"),
    (
        ("stock", "sz000001", 1200.0),  # Sina stock volume is shares.
        ("bond", "sz127080", 120.0),    # Shenzhen CB volume is sheets.
        ("index", "sh000001", 1200.0),  # Sina index volume is shares.
    ),
)
def test_three_providers_return_identical_normalized_minute_bars(
    asset, symbol, sina_raw_volume, monkeypatch,
):
    """Same OHLCV fixture must normalize to the same end-of-bar application unit."""
    import pandas as pd
    from pandas.testing import assert_frame_equal

    from infrastructure.market_data.providers import eastmoney, sina, tencent

    timestamp = pd.Timestamp("2026-12-14 09:35:00")
    canonical = pd.DataFrame({
        "datetime": [timestamp],
        "open": [100.0],
        "high": [101.0],
        "low": [99.0],
        "close": [100.5],
        "volume": [12.0],
    })

    # EastMoney and Tencent already expose volume in lots (手).
    monkeypatch.setattr(eastmoney, "em_kline", lambda *args, **kwargs: canonical.copy())
    monkeypatch.setattr(tencent, "bars_needed", lambda period, beg: 10)
    monkeypatch.setattr(tencent, "kline", lambda *args, **kwargs: canonical.copy())

    # Sina's low-level kline intentionally retains source units; its
    # minute_window boundary converts shares/sheets into lots (手).
    sina_raw = canonical.copy()
    sina_raw["volume"] = [sina_raw_volume]
    monkeypatch.setattr(sina, "bars_needed", lambda period, beg: 10)
    monkeypatch.setattr(sina, "kline", lambda *args, **kwargs: sina_raw.copy())

    actual = [
        eastmoney.minute_window(asset, symbol, 5, "20261214", "20261214"),
        sina.minute_window(asset, symbol, 5, "20261214", "20261214"),
        tencent.minute_window(asset, symbol, 5, "20261214", "20261214"),
    ]
    columns = ["datetime", "open", "high", "low", "close", "volume"]
    expected = canonical[columns].reset_index(drop=True)
    for frame in actual:
        assert_frame_equal(frame[columns].reset_index(drop=True), expected)
