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
