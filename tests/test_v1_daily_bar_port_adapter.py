from __future__ import annotations

from datetime import date

import pandas as pd

from application.ports.daily_bars import DailyBarRepository
from infrastructure.persistence.repositories.v1_daily_bar_port_adapter import (
    V1DailyBarRepositoryAdapter,
)


class FakeMarketBars:
    def __init__(self):
        self.calls = []

    def load_daily_page(self, *args, **kwargs):
        self.calls.append(("load", args, kwargs))
        return pd.DataFrame({"date": pd.to_datetime(["2026-12-14"])})

    def merge_daily(self, *args, **kwargs):
        self.calls.append(("merge", args, kwargs))


class FakeUniverse:
    def load_universe(self):
        return pd.DataFrame({"stock_code": ["600001"]})


def test_v1_daily_adapter_implements_port_and_delegates_to_repositories():
    bars = FakeMarketBars()
    adapter = V1DailyBarRepositoryAdapter(
        bars, FakeUniverse(), lambda: date(2026, 12, 14),
    )
    assert isinstance(adapter, DailyBarRepository)
    assert adapter.load_daily_page(
        "stock", "600001", "2026-12-11", 20, True,
    )["date"].dt.strftime("%Y-%m-%d").tolist() == ["2026-12-14"]
    frame = pd.DataFrame({"date": pd.to_datetime(["2026-12-14"])})
    adapter.merge_daily("stock", "600001", frame)
    assert adapter.last_trading_day() == date(2026, 12, 14)
    assert adapter.load_universe()["stock_code"].tolist() == ["600001"]
    assert [call[0] for call in bars.calls] == ["load", "merge"]
