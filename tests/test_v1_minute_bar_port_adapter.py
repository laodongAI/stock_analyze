from __future__ import annotations

from datetime import date, datetime

import pandas as pd

from application.ports.minute_bars import MinuteBarRepository
from infrastructure.persistence.repositories.v1_minute_bar_port_adapter import (
    V1MinuteBarRepositoryAdapter,
)


class FakeMarketBars:
    def __init__(self):
        self.calls = []

    def load_minute(self, *args):
        self.calls.append(("load_minute", args))
        return pd.DataFrame({"close": [1.0]})

    def load_minute_page(self, *args, **kwargs):
        self.calls.append(("load_minute_page", args, kwargs))
        return pd.DataFrame({"close": [2.0]})

    def merge_minute(self, *args, **kwargs):
        self.calls.append(("merge_minute", args, kwargs))
        return 1


def test_v1_adapter_implements_minute_bar_repository_port_and_delegates():
    bars = FakeMarketBars()
    ttl_calls = []
    adapter = V1MinuteBarRepositoryAdapter(
        market_bars=bars,
        ttl=lambda key, seconds, fn, force=False: (
            ttl_calls.append((key, seconds, force)) or fn()
        ),
        is_trading_time=lambda now: now is not None,
        is_trading_day=lambda day: day.weekday() < 5,
        last_trading_day=lambda now: date(2026, 12, 14),
    )
    assert isinstance(adapter, MinuteBarRepository)
    assert adapter.ttl("minute:123001", 5, lambda: "cached", force=True) == "cached"
    assert ttl_calls == [("minute:123001", 5, True)]
    assert adapter.load_minute("bond", "123001", "5")["close"].tolist() == [1.0]
    assert adapter.load_minute_page(
        "bond", "123001", "5", "2026-12-14 10:00:00", 100, True,
    )["close"].tolist() == [2.0]
    assert adapter.merge_minute(
        "bond", "123001", "5", pd.DataFrame({"datetime": []}),
    ) == 1
    assert adapter.is_trading_time(datetime(2026, 12, 14, 10, 0)) is True
    assert adapter.is_trading_day(date(2026, 12, 14)) is True
    assert adapter.last_trading_day(None) == date(2026, 12, 14)
