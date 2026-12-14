from __future__ import annotations

import pandas as pd

from infrastructure.market_data.providers.akshare_daily import AkShareDailyProvider


class FakeAkShare:
    def __init__(self):
        self.calls = []

    def stock_zh_a_hist_em(self, **kwargs):
        self.calls.append(("eastmoney", kwargs))
        return pd.DataFrame({"date": ["2026-12-14"]})

    def stock_zh_a_hist_sina(self, **kwargs):
        self.calls.append(("sina", kwargs))
        return pd.DataFrame({"date": ["2026-12-14"]})

    def stock_zh_index_daily(self, **kwargs):
        self.calls.append(("index", kwargs))
        return pd.DataFrame({"date": ["2026-12-14"]})


def test_akshare_daily_provider_resolves_daily_endpoints_and_market_prefixes():
    client = FakeAkShare()
    provider = AkShareDailyProvider(client)
    provider.fetch_daily("600001", "20261201", "20261214")
    provider.fetch_sina_daily("600001")
    provider.fetch_sina_daily("000001")
    provider.fetch_sina_daily("430047")
    provider.fetch_sina_stock_daily("600001", lambda code: f"sh{code}")
    provider.fetch_index_daily()

    assert client.calls[0] == (
        "eastmoney",
        {
            "symbol": "600001", "period": "daily",
            "start_date": "20261201", "end_date": "20261214",
            "adjust": "qfq",
        },
    )
    assert client.calls[1][1]["symbol"] == "sh600001"
    assert client.calls[2][1]["symbol"] == "sz000001"
    assert client.calls[3][1]["symbol"] == "bj430047"
    assert client.calls[4][1]["symbol"] == "sh600001"
    assert client.calls[5] == ("index", {"symbol": "sh000001"})
