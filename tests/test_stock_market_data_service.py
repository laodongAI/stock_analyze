from __future__ import annotations

import pandas as pd
import pytest

from application.services.stock_market_data import StockMarketDataService


class FakeProvider:
    def __init__(self, name, fail=False):
        self.name = name
        self.fail = fail
        self.calls = []

    def stock_symbol(self, code):
        return f"{self.name}:{code}"

    def minute_window(self, asset, symbol, period, beg, end):
        self.calls.append((asset, symbol, period, beg, end))
        if self.fail:
            raise RuntimeError(f"{self.name} unavailable")
        return pd.DataFrame({"datetime": pd.to_datetime(["2026-12-14 09:35"])})


@pytest.mark.parametrize(
    ("eastmoney_fails", "sina_fails", "expected_provider"),
    [(False, False, "eastmoney"), (True, False, "sina"), (True, True, "tencent")],
)
def test_stock_market_data_service_preserves_provider_fallback_order(
    eastmoney_fails, sina_fails, expected_provider
):
    providers = {
        "eastmoney": FakeProvider("eastmoney", eastmoney_fails),
        "sina": FakeProvider("sina", sina_fails),
        "tencent": FakeProvider("tencent"),
    }
    captured = {}

    def accumulate(asset, code, period, fetch_window, page_limit=None):
        captured.update(asset=asset, code=code, period=period, page_limit=page_limit)
        frame = fetch_window("20261214", "20261214")
        captured["volume_metadata"] = frame.attrs.get("volume_metadata")
        return frame

    service = StockMarketDataService(providers, accumulate)
    result = service.fetch_minute("600000", "5", page_limit=300)

    assert not result.empty
    assert captured == {
        "asset": "stock", "code": "600000", "period": "5", "page_limit": 300,
        "volume_metadata": {
            "source": {
                "eastmoney": "eastmoney_push2his",
                "sina": "sina_kline",
                "tencent": "tencent_kline",
            }[expected_provider],
            "unit": "手",
            "mode": "per_bar",
            "period": "5",
        },
    }
    assert len(providers[expected_provider].calls) == 1
    if expected_provider == "sina":
        assert len(providers["eastmoney"].calls) == 1
    if expected_provider == "tencent":
        assert len(providers["eastmoney"].calls) == 1
        assert len(providers["sina"].calls) == 1
