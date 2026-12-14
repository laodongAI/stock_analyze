from __future__ import annotations

import pandas as pd

from application.ports.stock_bars import StockBarRepository
from infrastructure.persistence.repositories.v1_stock_bar_port_adapter import (
    V1StockBarRepositoryAdapter,
)


class FakeMarketBars:
    def __init__(self):
        self.calls = []

    def load_daily_page(self, *args, **kwargs):
        self.calls.append(("daily", args, kwargs))
        return pd.DataFrame({"date": pd.to_datetime(["2026-12-14"])})

    def load_minute_page(self, *args, **kwargs):
        self.calls.append(("minute", args, kwargs))
        return pd.DataFrame({"datetime": pd.to_datetime(["2026-12-14 09:35"])})


def test_v1_stock_bar_adapter_implements_cursor_repository_port():
    bars = FakeMarketBars()
    adapter = V1StockBarRepositoryAdapter(bars)
    assert isinstance(adapter, StockBarRepository)
    assert len(adapter.load_daily_page("stock", "600001", limit=10)) == 1
    assert len(adapter.load_minute_page(
        "stock", "600001", "5", "2026-12-14 09:30:00", 20, True,
    )) == 1
    assert [call[0] for call in bars.calls] == ["daily", "minute"]
