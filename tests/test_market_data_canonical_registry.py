"""Registry integration for canonical provider facades."""
from infrastructure.market_data.canonical import CanonicalMarketDataProvider
from infrastructure.market_data.providers.registry import (
    get_canonical_market_data_provider,
    list_market_data_providers,
)


def test_every_registered_provider_can_be_wrapped_without_replacing_legacy_adapter():
    for provider_id in list_market_data_providers():
        facade = get_canonical_market_data_provider(provider_id)
        assert isinstance(facade, CanonicalMarketDataProvider)
        assert facade.provider_id == provider_id
        assert callable(facade.minute_bars)
        assert callable(facade.daily_bars)
        assert callable(facade.quote_snapshot)
