from __future__ import annotations

from datetime import date

import pandas as pd

from application.services.index_daily_history import IndexDailyHistoryService


class FakeIndexDailyRepository:
    def __init__(self, frame=None):
        self.frame = frame if frame is not None else pd.DataFrame(
            columns=["date", "open", "high", "low", "close", "volume"]
        )
        self.merged = []
        self.calls = []

    def load_daily_page(self, asset, code, before=None, limit=501, inclusive=False):
        self.calls.append((asset, code, before, limit))
        frame = self.frame
        if before is not None:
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


def _bars(day):
    return pd.DataFrame({
        "date": pd.to_datetime([day]), "open": [10.0], "high": [11.0],
        "low": [9.0], "close": [10.5], "volume": [100.0],
    })


def _service(repository, fetch, fallbacks=()):
    return IndexDailyHistoryService(
        repository=repository,
        fetch_eastmoney=fetch,
        fetch_fallbacks=fallbacks,
        normalizer=lambda frame, _column: frame.assign(
            date=pd.to_datetime(frame["date"])
        ),
        now=lambda: pd.Timestamp("2026-12-15 10:00"),
    )


def test_index_daily_history_syncs_a_bounded_window_and_returns_cursor_page():
    repository = FakeIndexDailyRepository()
    requested = []
    service = _service(
        repository,
        lambda code, beg, end: requested.append((code, beg, end)) or _bars("2026-12-14"),
    )
    rows = service.fetch_page("000001", limit=10)
    assert len(rows) == 1
    assert requested == [("000001", "20211216", "20261215")]
    assert repository.merged[0][0:2] == ("index", "000001")
    assert repository.calls[-1] == ("index", "000001", None, 10)


def test_index_daily_history_uses_local_snapshot_when_provider_fails():
    repository = FakeIndexDailyRepository(_bars("2026-12-11"))
    service = _service(
        repository, lambda *args: (_ for _ in ()).throw(RuntimeError("provider down")),
    )
    rows = service.fetch_page("000001", limit=10)
    assert rows["date"].dt.strftime("%Y-%m-%d").tolist() == ["2026-12-11"]
    assert repository.merged == []


def test_index_daily_history_skips_sync_when_latest_trading_day_is_present():
    repository = FakeIndexDailyRepository(_bars("2026-12-14"))
    service = _service(
        repository, lambda *args: (_ for _ in ()).throw(AssertionError("no network")),
    )
    rows = service.fetch_page("000001", limit=10)
    assert len(rows) == 1
    assert repository.merged == []


def test_index_daily_history_applies_exclusive_cursor_after_sync_check():
    repository = FakeIndexDailyRepository(_bars("2026-12-14"))
    service = _service(
        repository, lambda *args: (_ for _ in ()).throw(AssertionError("no network")),
    )
    rows = service.fetch_page("000001", limit=10, before=pd.Timestamp("2026-12-14"))
    assert rows.empty
    assert repository.calls[-1] == ("index", "000001", "2026-12-14", 10)



def test_index_daily_history_falls_back_from_eastmoney_to_sina():
    repository = FakeIndexDailyRepository()
    calls = []

    def eastmoney(*args):
        calls.append("eastmoney")
        raise RuntimeError("EastMoney unavailable")

    def sina(code, beg, end):
        calls.append("sina")
        assert (code, beg, end) == ("000001", "20211216", "20261215")
        return _bars("2026-12-14")

    def tencent(*args):
        calls.append("tencent")
        raise AssertionError("Tencent should not be called after Sina succeeds")

    service = _service(
        repository, eastmoney, (("sina", sina), ("tencent", tencent)),
    )
    rows = service.fetch_page("000001", limit=10)

    assert len(rows) == 1
    assert calls == ["eastmoney", "sina"]
    assert repository.merged[0][2].attrs["source_provider"] == "sina"


def test_index_daily_history_tries_tencent_when_eastmoney_is_empty_and_sina_fails():
    repository = FakeIndexDailyRepository()
    calls = []

    def eastmoney(*args):
        calls.append("eastmoney")
        return pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume"])

    def sina(*args):
        calls.append("sina")
        raise RuntimeError("Sina unavailable")

    def tencent(*args):
        calls.append("tencent")
        return _bars("2026-12-14")

    service = _service(
        repository, eastmoney, (("sina", sina), ("tencent", tencent)),
    )
    rows = service.fetch_page("000001", limit=10)

    assert len(rows) == 1
    assert calls == ["eastmoney", "sina", "tencent"]
    assert repository.merged[0][2].attrs["source_provider"] == "tencent"


def test_index_daily_history_full_view_uses_exclusive_cursor_pages():
    dates = pd.date_range("2026-05-24", periods=205, freq="D")
    repository = FakeIndexDailyRepository(pd.DataFrame({
        "date": dates, "open": 10.0, "high": 11.0, "low": 9.0,
        "close": 10.5, "volume": 100.0,
    }))
    service = _service(
        repository, lambda *args: (_ for _ in ()).throw(AssertionError("already current")),
    )

    rows = service.fetch_history("000001", page_size=100)

    assert len(rows) == 205
    assert rows["date"].is_monotonic_increasing
    assert rows["date"].is_unique
    assert [call[2] for call in repository.calls] == [
        None, None, "2026-09-06", "2026-05-29",
    ]


def test_index_daily_history_provider_failure_has_per_code_cooldown():
    repository = FakeIndexDailyRepository()
    calls = []

    def unavailable(*args):
        calls.append(args)
        raise RuntimeError("provider down")

    service = _service(repository, unavailable)
    service.fetch_page("000001", limit=10)
    service.fetch_page("000001", limit=10)

    assert len(calls) == 1


def test_index_daily_history_cooldown_is_independent_per_index_code():
    repository = FakeIndexDailyRepository()
    calls = []

    def unavailable(code, *args):
        calls.append(code)
        raise RuntimeError("provider down")

    service = _service(repository, unavailable)
    service.fetch_page("000001", limit=10)
    service.fetch_page("399006", limit=10)

    assert calls == ["000001", "399006"]


def test_index_daily_history_rejects_stale_eastmoney_window_before_sina_fallback():
    repository = FakeIndexDailyRepository()
    calls = []

    def eastmoney(*args):
        calls.append("eastmoney")
        return _bars("2026-12-11")

    def sina(*args):
        calls.append("sina")
        return _bars("2026-12-14")

    service = _service(repository, eastmoney, (("sina", sina),))
    rows = service.fetch_page("000001", limit=10)

    assert rows["date"].dt.strftime("%Y-%m-%d").tolist() == ["2026-12-14"]
    assert calls == ["eastmoney", "sina"]
    assert repository.merged[0][2].attrs["source_provider"] == "sina"

def test_index_daily_history_health_observer_records_fallback_with_one_correlation_id():
    repository = FakeIndexDailyRepository()
    events = []

    def eastmoney(*args):
        raise RuntimeError("eastmoney unavailable")

    def sina(*args):
        return _bars("2026-12-14")

    service = IndexDailyHistoryService(
        repository=repository,
        fetch_eastmoney=eastmoney,
        fetch_fallbacks=(("sina", sina),),
        normalizer=lambda frame, _column: frame.assign(date=pd.to_datetime(frame["date"])),
        now=lambda: pd.Timestamp("2026-12-15 10:00"),
        health_observer=lambda **event: events.append(event),
    )
    rows = service.fetch_page("399006", limit=10)

    assert len(rows) == 1
    assert [event["provider"] for event in events] == ["eastmoney", "sina"]
    assert [event["success"] for event in events] == [False, True]
    assert events[0]["correlation_id"] == events[1]["correlation_id"]
    assert events[1]["fallback_used"] is True
