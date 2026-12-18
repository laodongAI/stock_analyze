from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pandas as pd

from application.ports.minute_bars import MinuteBarRepository
from application.services.market_data_sync import MarketDataSyncService


class FakeMinuteRepository:
    def __init__(self, trading=True, frame=None):
        self.trading = trading
        self.frame = frame if frame is not None else pd.DataFrame(
            columns=["datetime", "open", "high", "low", "close", "volume"]
        )
        self.merged = []
        self.ttl_calls = []

    def ttl(self, key, seconds, fn, force=False):
        self.ttl_calls.append((key, seconds))
        return fn()

    def load_minute(self, asset, code, period):
        return self.frame.copy()

    def load_minute_page(self, asset, code, period, before=None, limit=501, inclusive=False):
        return self.frame.tail(limit).copy()

    def merge_minute(self, asset, code, period, frame, volume_metadata=None):
        self.merged.append((asset, code, period, volume_metadata))
        self.frame = frame.copy()

    def is_trading_time(self, now=None):
        return self.trading

    def is_trading_day(self, day):
        return day.weekday() < 5

    def last_trading_day(self, now=None):
        day = now.date() if now is not None else date(2026, 12, 14)
        while day.weekday() >= 5:
            day = date.fromordinal(day.toordinal() - 1)
        return day


def _service(repository, now):
    return MarketDataSyncService(
        repository=repository,
        fetch_params=SimpleNamespace(
            minute_ttl=10, initial_bars=2, overlap_bars=2, max_gap_bars=2000
        ),
        normalizer=lambda frame, _time_col: frame.copy(),
        logger=__import__("logging").getLogger("test-market-sync"),
        now=lambda: pd.Timestamp(now),
        monotonic=lambda: 100.0,
    )


def test_market_data_sync_service_uses_repository_port_and_persists_fetched_bars():
    repository = FakeMinuteRepository(trading=True)
    service = _service(repository, "2026-12-14 10:00:00")
    calls = []

    def fetch_window(beg, end):
        calls.append((beg, end))
        return pd.DataFrame({
            "datetime": pd.to_datetime(["2026-12-14 09:55"]),
            "open": [10.0], "high": [11.0], "low": [9.0],
            "close": [10.5], "volume": [100.0],
        })

    result = service.accumulate_minute(
        "bond", "123001", "5", fetch_window,
        volume_metadata={"source": "eastmoney_push2his", "unit": "手",
                         "mode": "per_bar", "period": "5"},
    )

    assert calls == [("20261214", "20261214")]
    assert len(repository.merged) == 1
    assert repository.merged[0][3]["unit"] == "手"
    assert len(result) == 1
    assert repository.ttl_calls == [("bond_min_123001_5", 10)]


def test_market_data_sync_service_does_not_fetch_when_closed_snapshot_is_complete():
    frame = pd.DataFrame({
        "datetime": pd.to_datetime(["2026-12-14 15:00"]),
        "open": [10.0], "high": [11.0], "low": [9.0],
        "close": [10.5], "volume": [100.0],
    })
    repository = FakeMinuteRepository(trading=False, frame=frame)
    service = _service(repository, "2026-12-14 16:00:00")
    calls = []

    result = service.accumulate_minute(
        "bond", "123001", "5",
        lambda beg, end: calls.append((beg, end)),
    )

    assert calls == []
    assert result.iloc[-1]["datetime"] == pd.Timestamp("2026-12-14 15:00")
    assert isinstance(repository, MinuteBarRepository)


def test_market_data_sync_service_persists_provider_metadata_from_fetched_frame():
    repository = FakeMinuteRepository(trading=True)
    service = _service(repository, "2026-12-14 10:00:00")
    metadata = {
        "source": "sina",
        "unit": "手",
        "mode": "per_bar",
        "period": "5",
    }
    frame = pd.DataFrame({
        "datetime": pd.to_datetime(["2026-12-14 09:55"]),
        "open": [10.0], "high": [11.0], "low": [9.0],
        "close": [10.5], "volume": [100.0],
    })
    frame.attrs["volume_metadata"] = metadata

    service.accumulate_minute(
        "stock", "600000", "5", lambda beg, end: frame,
    )

    assert repository.merged[0][3] == metadata


def test_market_data_sync_service_cools_down_empty_provider_windows():
    repository = FakeMinuteRepository(trading=True)
    service = _service(repository, "2026-12-14 10:00:00")
    calls = []

    def empty_window(beg, end):
        calls.append((beg, end))
        return pd.DataFrame(
            columns=["datetime", "open", "high", "low", "close", "volume"]
        )

    first = service.accumulate_minute("bond", "123001", "5", empty_window)
    second = service.accumulate_minute("bond", "123001", "5", empty_window)

    assert first.empty and second.empty
    assert calls == [("20261214", "20261214")]
    assert repository.merged == []
    assert service.gap_cooldown[("bond", "123001", "5")] == 100.0
