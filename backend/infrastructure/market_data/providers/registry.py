"""Registry for normalized market-data provider adapters and capability declarations."""
from __future__ import annotations

from application.ports.market_data import MarketDataProvider
from infrastructure.market_data.canonical import CanonicalMarketDataProvider

from . import eastmoney, sina, tencent
from .capabilities import (
    ProviderCapabilitySpec,
    get_provider_capability,
    list_provider_capabilities,
    validate_provider_capability_registry,
)

_PROVIDERS: dict[str, MarketDataProvider] = {
    eastmoney.provider.PROVIDER_NAME: eastmoney.provider,
    sina.PROVIDER_NAME: sina,
    tencent.PROVIDER_NAME: tencent,
}

validate_provider_capability_registry(tuple(_PROVIDERS))


def get_market_data_provider(name: str) -> MarketDataProvider:
    """Return a configured provider by stable name."""
    try:
        return _PROVIDERS[name]
    except KeyError as exc:
        raise ValueError(f"unknown market-data provider: {name}") from exc


def list_market_data_providers() -> tuple[str, ...]:
    """Return provider names in registry insertion order."""
    return tuple(_PROVIDERS)


def get_canonical_market_data_provider(name: str) -> CanonicalMarketDataProvider:
    """Return a canonical facade without changing the legacy provider API."""
    return CanonicalMarketDataProvider(name, get_market_data_provider(name))


def get_market_data_provider_spec(name: str) -> ProviderCapabilitySpec:
    """Return conservative, immutable capability metadata for a provider."""
    if name not in _PROVIDERS:
        raise ValueError(f"unknown market-data provider capability: {name}")
    return get_provider_capability(name)


def list_market_data_provider_specs() -> tuple[ProviderCapabilitySpec, ...]:
    """Return capability metadata in provider registry order."""
    return list_provider_capabilities()


__all__ = [
    "get_market_data_provider", "get_canonical_market_data_provider",
    "list_market_data_providers",
    "get_market_data_provider_spec", "list_market_data_provider_specs",
]
