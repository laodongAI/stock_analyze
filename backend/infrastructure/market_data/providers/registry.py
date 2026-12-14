"""Registry for normalized market-data provider adapters."""
from __future__ import annotations

from backend.application.ports.market_data import MarketDataProvider

from . import sina, tencent

_PROVIDERS: dict[str, MarketDataProvider] = {
    sina.PROVIDER_NAME: sina,
    tencent.PROVIDER_NAME: tencent,
}


def get_market_data_provider(name: str) -> MarketDataProvider:
    """Return a configured provider by stable name."""
    try:
        return _PROVIDERS[name]
    except KeyError as exc:
        raise ValueError(f"unknown market-data provider: {name}") from exc


def list_market_data_providers() -> tuple[str, ...]:
    """Return provider names in registry insertion order."""
    return tuple(_PROVIDERS)


__all__ = ["get_market_data_provider", "list_market_data_providers"]
