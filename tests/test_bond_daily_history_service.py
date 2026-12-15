from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from application.services.bond_daily_history import BondDailyHistoryService


class FakeDailyBars:
    def __init__(self, frame=None):
        self.frame = frame if frame is not None else pd.DataFrame(
            columns=["date", "open", "high", "low", "close", "volume"]
        )
        self.merged = []
        self.page_calls = []

    def load_daily_page(self, asset, code, before=None, limit=501, inclusive=False):
        self.page_calls.append((asset, code, before, limit))
        frame = self.frame
        if before:
            frame = frame[frame["date"] < pd.Timestamp(before)]
        return frame.tail(limit).reset_index(drop=True)

    def merge_daily(self, asset, code, frame):
        self.merged.append((asset, code, frame.copy()))
        self.frame = pd.concat([self.frame, frame], ignore_index=True)
        self.frame = self.frame.drop_duplicates("date").sort_values("date").reset_index(drop=True)

    def last_trading_day(self):
        return date(2026, 12, 14)

    def load_universe(self):
        return pd.DataFrame()


def _frame(day="2026-12-14"):
    return pd.DataFrame({
        "date": pd.to_datetime([day]),
        "open": [100.0], "high": [102.0], "low": [99.0],
        "close": [101.0], "volume": [120.0],
    })


def _service(repository, *, eastmoney, sina, tencent, fetched=False):
    marked = []
    return BondDailyHistoryService(
        repository=repository,
        fetch_eastmoney=eastmoney,
        fetch_sina=sina,
        fetch_tencent=tencent,
        normalizer=lambda frame, _column: frame.copy(),
        fetched_today=lambda key: fetched,
        mark_fetched=marked.append,
        now=lambda: pd.Timestamp("2026-12-15 10:00:00"),
    ), marked


def test_bond_daily_history_uses_eastmoney_and_returns_bounded_page():
    repository = FakeDailyBars()
    service, marked = _service(
        repository,
        eastmoney=lambda code, beg, end: _frame(),
        sina=lambda code: pytest.fail("Sina must not be called"),
        tencent=lambda code: pytest.fail("Tencent must not be called"),
    )
    rows, has_more = service.fetch_page("127080", limit=100)
    assert len(rows) == 1
    assert has_more is False
    assert repository.merged[0][0:2] == ("bond", "127080")
    assert marked == ["bond_daily_127080"]


def test_bond_daily_history_falls_back_eastmoney_to_sina():
    repository = FakeDailyBars()
    calls = []
    def fail(*args):
        raise RuntimeError("EastMoney unavailable")
    service, _ = _service(
        repository,
        eastmoney=fail,
        sina=lambda code: calls.append(("sina", code)) or _frame(),
        tencent=lambda code: pytest.fail("Tencent must not be called"),
    )
    rows, _ = service.fetch_page("127080")
    assert len(rows) == 1
    assert calls == [("sina", "127080")]


def test_bond_daily_history_falls_back_to_tencent_after_sina_failure():
    repository = FakeDailyBars()
    calls = []
    def fail(*args):
        raise RuntimeError("provider unavailable")
    service, _ = _service(
        repository,
        eastmoney=fail,
        sina=fail,
        tencent=lambda code: calls.append(("tencent", code)) or _frame(),
    )
    rows, _ = service.fetch_page("127080")
    assert len(rows) == 1
    assert calls == [("tencent", "127080")]


def test_bond_daily_history_reuses_complete_local_page_without_network():
    repository = FakeDailyBars(_frame())
    service, marked = _service(
        repository,
        eastmoney=lambda *args: pytest.fail("network must not be called"),
        sina=lambda *args: pytest.fail("network must not be called"),
        tencent=lambda *args: pytest.fail("network must not be called"),
    )
    rows, has_more = service.fetch_page("127080", limit=100)
    assert len(rows) == 1
    assert has_more is False
    assert marked == []



def test_bond_daily_history_preserves_empty_eastmoney_response_without_fallback():
    repository = FakeDailyBars()
    empty = pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume"])
    service, marked = _service(
        repository,
        eastmoney=lambda *args: empty,
        sina=lambda *args: pytest.fail("empty primary response is not an exception"),
        tencent=lambda *args: pytest.fail("empty primary response is not an exception"),
    )
    rows, has_more = service.fetch_page("127080")
    assert rows.empty
    assert has_more is False
    assert repository.merged == []
    assert marked == ["bond_daily_127080"]


def test_bond_daily_history_honors_fetched_today_for_stale_local_snapshot():
    repository = FakeDailyBars(_frame("2026-12-11"))
    service, marked = _service(
        repository,
        eastmoney=lambda *args: pytest.fail("already fetched today"),
        sina=lambda *args: pytest.fail("already fetched today"),
        tencent=lambda *args: pytest.fail("already fetched today"),
        fetched=True,
    )
    rows, _ = service.fetch_page("127080")
    assert len(rows) == 1
    assert marked == []
