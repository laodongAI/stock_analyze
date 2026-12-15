import pandas as pd

from application.services.bond_sr_query import BondSupportResistanceQueryService


class _Cache:
    def __init__(self, trading):
        self.trading = trading
        self.calls = []

    def is_trading_time(self):
        return self.trading

    def get_or_build(self, key, ttl, loader):
        self.calls.append((key, ttl))
        return loader()


def test_bond_sr_query_uses_intraday_and_closed_market_ttl_and_ohlc_order():
    cache = _Cache(True)
    frame = pd.DataFrame([{"open": 1, "close": 2, "low": 0.5, "high": 3}])
    service = BondSupportResistanceQueryService(
        fetch_bond_tail=lambda code, period: frame,
        quote_cache=cache, supported_periods=("5", "15"),
    )
    result = service.query("123001", "15")
    assert result["ohlc"] == [[1, 2, 0.5, 3]]
    assert cache.calls[-1] == ("bond_sr_ohlc_123001_15", 10)
    cache.trading = False
    service.query("123001", "15")
    assert cache.calls[-1][1] == 600
