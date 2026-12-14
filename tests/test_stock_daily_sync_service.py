from __future__ import annotations

import pandas as pd

from application.services.stock_daily_sync import StockDailySyncService


def _frame(dates):
    size = len(dates)
    return pd.DataFrame({
        "date": pd.to_datetime(dates), "open": [10.0] * size,
        "high": [11.0] * size, "low": [9.0] * size,
        "close": [10.5] * size, "volume": [1000.0] * size,
    })


class FakeDailyRepository:
    def __init__(self, universe=None):
        self.rows = {}
        self.universe = universe
        self.merges = []

    def load_daily_page(self, asset, code, before=None, limit=501, inclusive=False):
        frame = self.rows.get((asset, code), _frame([])).copy()
        if before:
            frame = frame[frame["date"] < pd.Timestamp(before)]
        return frame.tail(limit).reset_index(drop=True)

    def merge_daily(self, asset, code, frame):
        key = (asset, code)
        current = self.rows.get(key, _frame([]))
        self.rows[key] = (
            pd.concat([current, frame], ignore_index=True)
            .drop_duplicates("date", keep="last").sort_values("date")
            .reset_index(drop=True)
        )
        self.merges.append((asset, code, len(frame)))

    def last_trading_day(self):
        return pd.Timestamp("2026-12-14").date()

    def load_universe(self):
        return self.universe


def _normalizer(frame, column):
    result = frame.copy()
    result[column] = pd.to_datetime(result[column])
    return result


def _service(repo, **kwargs):
    defaults = {
        "repository": repo,
        "fetch_eastmoney": lambda symbol, beg, end: _frame(["2026-12-14"]),
        "fetch_fallback": lambda symbol: _frame(["2026-12-11", "2026-12-14"]),
        "normalizer": _normalizer,
        "now": lambda: pd.Timestamp("2026-12-14 16:00:00"),
        "sleep": lambda seconds: None,
    }
    defaults.update(kwargs)
    return StockDailySyncService(**defaults)


def test_fetch_page_syncs_eastmoney_incrementally_and_reads_local_page():
    repository = FakeDailyRepository()
    calls = []
    service = _service(
        repository,
        fetch_eastmoney=lambda symbol, beg, end: (
            calls.append((symbol, beg, end)) or _frame(["2026-12-14"])
        ),
    )
    page = service.fetch_page("600001", limit=10)
    assert calls == [("600001", "20211215", "20261214")]
    assert page["date"].dt.strftime("%Y-%m-%d").tolist() == ["2026-12-14"]
    assert repository.merges == [("stock", "600001", 1)]


def test_fetch_page_falls_back_and_does_not_overwrite_existing_history():
    repository = FakeDailyRepository()
    repository.rows[("stock", "600001")] = _frame(["2026-12-11"])
    service = _service(
        repository,
        fetch_eastmoney=lambda *args: (_ for _ in ()).throw(RuntimeError("EM down")),
        fetch_fallback=lambda symbol: _frame([
            "2026-12-10", "2026-12-11", "2026-12-14",
        ]),
    )
    page = service.fetch_page("600001", limit=10)
    assert page["date"].dt.strftime("%Y-%m-%d").tolist() == [
        "2026-12-10", "2026-12-11", "2026-12-14",
    ]
    assert repository.merges[-1] == ("stock", "600001", 3)


def test_bulk_sync_deduplicates_codes_and_isolates_symbol_failures():
    universe = pd.DataFrame({
        "stock_code": ["600001", "000001", None, "600001", "abc"],
    })
    repository = FakeDailyRepository(universe)
    calls = []
    def fetch(symbol, beg, end):
        calls.append(symbol)
        return _frame(["2026-12-14"])
    original_load = repository.load_daily_page
    def load_with_one_failure(asset, code, before=None, limit=501, inclusive=False):
        if code == "600001":
            raise RuntimeError("injected repository read failure")
        return original_load(asset, code, before, limit, inclusive)
    repository.load_daily_page = load_with_one_failure
    service = _service(repository, fetch_eastmoney=fetch)
    result = service.sync_all(sleep_sec=0)
    assert result["total"] == 2
    assert result["synced"] == 1
    assert result["fail"] == 1
    assert len(result["errors"]) == 1
    assert calls == ["000001"]


def test_bulk_sync_handles_missing_universe_contract():
    service = _service(FakeDailyRepository(pd.DataFrame({"code": ["600001"]})))
    assert service.sync_all(sleep_sec=0) == {
        "total": 0, "synced": 0, "fail": 0, "errors": [],
    }
