from __future__ import annotations

from datetime import datetime

from infrastructure.market_data.providers.eastmoney_board_map import (
    EastMoneyBoardMapProvider,
)


class FakeCache:
    def __init__(self, payload=None):
        self.payload = payload
        self.saved = []

    def load(self):
        return self.payload

    def save(self, payload):
        self.payload = payload
        self.saved.append(payload)


def test_board_map_provider_fetches_pages_and_persists_daily_cache():
    cache = FakeCache()
    calls = []
    pages = {
        1: [{"f14": "银行", "f12": "BK0475"}],
        2: [{"f14": "证券", "f12": "BK0480"}],
        3: [],
    }
    def fetch_json(path, params, hosts, timeout):
        page = int(params["pn"])
        calls.append((path, params, hosts, timeout))
        return {"data": {"diff": pages[page]}}

    provider = EastMoneyBoardMapProvider(
        cache, fetch_json, ["eastmoney-host"], "ut-token",
        now=lambda: datetime(2026, 12, 14),
        monotonic=lambda: 100.0,
    )
    result = provider.get_map()
    assert result == {"银行": "BK0475", "证券": "BK0480"}
    assert [call[1]["pn"] for call in calls] == ["1", "2", "3"]
    assert calls[0][1]["fields"] == "f12,f14"
    assert calls[0][2] == ["eastmoney-host"]
    assert calls[0][3] == 15.0
    assert cache.saved[0]["date"] == "2026-12-14"
    assert cache.saved[0]["codes"] == result


def test_board_map_provider_uses_today_cache_without_network():
    cache = FakeCache({
        "date": "2026-12-14",
        "codes": {"银行": "BK0475"},
    })
    provider = EastMoneyBoardMapProvider(
        cache,
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("fresh board cache should avoid network")
        ),
        [], "token", now=lambda: datetime(2026, 12, 14),
    )
    assert provider.get_map() == {"银行": "BK0475"}


def test_board_map_provider_falls_back_to_stale_cache_and_cools_down():
    cache = FakeCache({
        "date": "2026-12-13",
        "codes": {"银行": "BK0475"},
    })
    calls = []
    def failing_fetch(*args, **kwargs):
        calls.append(args)
        raise RuntimeError("network unavailable")

    provider = EastMoneyBoardMapProvider(
        cache, failing_fetch, ["host"], "token",
        now=lambda: datetime(2026, 12, 14),
        monotonic=lambda: 100.0,
    )
    assert provider.get_map() == {"银行": "BK0475"}
    assert len(calls) == 1
    assert provider.get_map() == {"银行": "BK0475"}
    assert len(calls) == 1
    assert provider._fail_until == 400.0
