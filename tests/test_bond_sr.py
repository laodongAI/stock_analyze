# -*- coding: utf-8 -*-
"""轻量支撑阻力行情接口：只返回 OHLC，避免调用完整详情接口计算无关指标。"""
import pandas as pd
import pytest

from server.routers import quotes
from stock_analysis import bonds


@pytest.mark.parametrize(("trading", "expected_ttl"), [(True, 10), (False, 600)])
def test_bond_sr_returns_only_ohlc_and_uses_market_ttl(monkeypatch, trading, expected_ttl):
    df = pd.DataFrame({
        "open": [10.0, 11.0],
        "close": [10.5, 11.5],
        "low": [9.8, 10.8],
        "high": [10.8, 11.8],
        "volume": [100.0, 120.0],
    })
    monkeypatch.setattr(bonds, "fetch_bond_kline_tail", lambda *args, **kwargs: df)
    monkeypatch.setattr(quotes.store, "is_trading_time", lambda *args, **kwargs: trading)
    seen = {}

    def fake_ttl(key, seconds, fn):
        seen["key"] = key
        seen["seconds"] = seconds
        return fn()

    monkeypatch.setattr(quotes.store, "ttl", fake_ttl)
    result = quotes.bond_sr("123456", "15")

    assert seen == {"key": "bond_sr_ohlc_123456_15", "seconds": expected_ttl}
    assert result == {
        "code": "123456",
        "period": "15",
        "ohlc": [[10.0, 10.5, 9.8, 10.8], [11.0, 11.5, 10.8, 11.8]],
    }
    assert set(result) == {"code", "period", "ohlc"}


def test_bond_sr_empty_history_returns_empty_ohlc(monkeypatch):
    monkeypatch.setattr(bonds, "fetch_bond_kline_tail", lambda *args, **kwargs: pd.DataFrame())
    monkeypatch.setattr(quotes.store, "is_trading_time", lambda *args, **kwargs: False)
    monkeypatch.setattr(quotes.store, "ttl", lambda key, seconds, fn: fn())

    assert quotes.bond_sr("123456", "daily") == {
        "code": "123456", "period": "daily", "ohlc": [],
    }


def test_bond_sr_rejects_invalid_code():
    result = quotes.bond_sr("12345", "15")
    assert result.status_code == 400
