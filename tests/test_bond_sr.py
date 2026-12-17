# -*- coding: utf-8 -*-
"""轻量支撑阻力行情接口：只返回 OHLC，避免调用完整详情接口计算无关指标。"""
import pandas as pd
import pytest

from server.routers import quotes
from application.services.bond_sr_query import BondSupportResistanceQueryService



class _QueryCache:
    def __init__(self, trading):
        self.trading = trading
        self.seen = {}

    def is_trading_time(self):
        return self.trading

    def get_or_build(self, key, ttl, loader):
        self.seen.update(key=key, seconds=ttl)
        return loader()


@pytest.mark.parametrize(("trading", "expected_ttl"), [(True, 10), (False, 600)])
def test_bond_sr_returns_only_ohlc_and_uses_market_ttl(monkeypatch, trading, expected_ttl):
    df = pd.DataFrame({
        "open": [10.0, 11.0],
        "close": [10.5, 11.5],
        "low": [9.8, 10.8],
        "high": [10.8, 11.8],
        "volume": [100.0, 120.0],
    })
    cache = _QueryCache(trading)
    service = BondSupportResistanceQueryService(
        fetch_bond_tail=lambda _code, _period: df,
        quote_cache=cache, supported_periods=("5", "15"),
    )
    monkeypatch.setattr(quotes, "get_bond_sr_query_service", lambda: service)
    result = quotes.bond_sr("123456", "15")

    assert cache.seen == {"key": "bond_sr_ohlc_123456_15", "seconds": expected_ttl}
    assert result == {
        "code": "123456",
        "period": "15",
        "ohlc": [[10.0, 10.5, 9.8, 10.8], [11.0, 11.5, 10.8, 11.8]],
    }
    assert set(result) == {"code", "period", "ohlc"}


def test_bond_sr_empty_history_returns_empty_ohlc(monkeypatch):
    service = BondSupportResistanceQueryService(
        fetch_bond_tail=lambda _code, _period: pd.DataFrame(),
        quote_cache=_QueryCache(False), supported_periods=("daily",),
    )
    monkeypatch.setattr(quotes, "get_bond_sr_query_service", lambda: service)

    assert quotes.bond_sr("123456", "daily") == {
        "code": "123456", "period": "daily", "ohlc": [],
    }


def test_bond_sr_rejects_invalid_code():
    result = quotes.bond_sr("12345", "15")
    assert result.status_code == 400
