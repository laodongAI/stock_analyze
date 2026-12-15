from __future__ import annotations

import pandas as pd
import pytest

from application.services.stock_kline_history import StockKlineHistoryService


class FakeStockBars:
    def __init__(self):
        self.calls = []

    def load_daily_page(self, asset, code, before=None, limit=501, inclusive=False):
        self.calls.append(("daily", asset, code, before, limit, inclusive))
        dates = pd.date_range("2026-01-01", periods=limit, freq="D")
        frame = pd.DataFrame({"date": dates, "close": range(limit)})
        if before:
            frame = frame[frame["date"] < pd.Timestamp(before)]
        return frame.tail(limit).reset_index(drop=True)

    def load_minute_page(self, asset, code, period, before=None, limit=501, inclusive=False):
        self.calls.append(("minute", asset, code, period, before, limit, inclusive))
        dates = pd.date_range("2026-12-01 09:30", periods=1000, freq="5min")
        frame = pd.DataFrame({
            "datetime": dates, "date": dates.normalize(),
            "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5,
            "volume": 100.0,
        })
        if before:
            frame = frame[frame["datetime"] <= pd.Timestamp(before) if inclusive
                          else frame["datetime"] < pd.Timestamp(before)]
        return frame.tail(limit).reset_index(drop=True)


def _service(repository=None):
    return StockKlineHistoryService(
        repository or FakeStockBars(),
        resample_minute=lambda frame, period: frame,
        resample_weekly=lambda frame: frame,
    )


def test_daily_history_page_is_bounded_and_reports_has_more():
    repository = FakeStockBars()
    rows, has_more = _service(repository).fetch_page("600001", "daily", limit=20)
    assert len(rows) == 20
    assert has_more is True
    assert repository.calls[0][0:5] == ("daily", "stock", "600001", None, 21)


def test_minute_cursor_is_exclusive_and_period_is_not_fetched_from_network():
    repository = FakeStockBars()
    cursor = pd.Timestamp("2026-12-01 15:00:00")
    rows, has_more = _service(repository).fetch_page(
        "600001", "5", before=cursor, limit=10,
    )
    assert len(rows) == 10
    assert has_more is True
    assert rows["datetime"].max() < cursor
    assert repository.calls[0][0:7] == (
        "minute", "stock", "600001", "5", cursor.strftime("%Y-%m-%d %H:%M:%S"),
        11, False,
    )


def test_aggregated_minute_page_requests_warmup_and_filters_cursor():
    repository = FakeStockBars()
    cursor = pd.Timestamp("2026-12-01 10:00:00")
    rows, _ = _service(repository).fetch_page(
        "600001", "15", before=cursor, limit=8,
    )
    assert rows["datetime"].max() < cursor
    call = repository.calls[0]
    assert call[0:4] == ("minute", "stock", "600001", "5")
    assert call[-1] is True


def test_weekly_page_reads_daily_warmup_and_rejects_unsupported_period():
    repository = FakeStockBars()
    rows, _ = _service(repository).fetch_page("600001", "weekly", limit=5)
    assert len(rows) == 5
    assert repository.calls[0][0] == "daily"
    with pytest.raises(ValueError, match="不支持"):
        _service(repository).fetch_page("600001", "2")



def test_initial_stock_page_syncs_then_delegates_to_cursor_reader(monkeypatch):
    from stock_analysis import data

    calls = []
    frame = pd.DataFrame({"datetime": pd.to_datetime(["2026-12-14 15:00"])})
    monkeypatch.setattr(
        data, "fetch_minute",
        lambda symbol, period, page_limit=None: calls.append(
            ("minute", symbol, period, page_limit)
        ),
    )
    monkeypatch.setattr(
        data, "_stock_daily_page",
        lambda symbol, limit, before=None: calls.append(
            ("daily", symbol, limit, before)
        ),
    )
    monkeypatch.setattr(
        data, "fetch_stock_kline_page",
        lambda symbol, period, before=None, limit=500: (
            calls.append(("page", symbol, period, before, limit))
            or (frame, True)
        ),
    )

    rows, has_more = data.fetch_stock_kline_initial_page(
        "600001", "15", limit=200,
    )
    assert rows.equals(frame)
    assert has_more is True
    assert calls == [
        ("minute", "600001", "5", 609),
        ("page", "600001", "15", None, 200),
    ]


def test_initial_daily_stock_page_only_triggers_sync_before_local_page(monkeypatch):
    from stock_analysis import data

    calls = []
    frame = pd.DataFrame({"date": pd.to_datetime(["2026-12-14"])})
    monkeypatch.setattr(
        data, "_stock_daily_page",
        lambda symbol, limit, before=None: calls.append(
            ("sync", symbol, limit)
        ),
    )
    monkeypatch.setattr(
        data, "fetch_stock_kline_page",
        lambda symbol, period, before=None, limit=500: (
            calls.append(("page", symbol, period, before, limit))
            or (frame, False)
        ),
    )
    rows, has_more = data.fetch_stock_kline_initial_page(
        "600001", "daily", limit=150,
    )
    assert rows.equals(frame)
    assert has_more is False
    assert calls == [
        ("sync", "600001", 1),
        ("page", "600001", "daily", None, 150),
    ]



def test_large_60m_and_weekly_pages_request_enough_source_bars():
    minute_repository = FakeStockBars()
    _service(minute_repository).fetch_page("600001", "60", limit=1000)
    assert minute_repository.calls[0][5] == 12036

    daily_repository = FakeStockBars()
    _service(daily_repository).fetch_page("600001", "weekly", limit=1000)
    assert daily_repository.calls[0][4] == 7021


def test_large_60m_initial_page_sync_uses_same_warmup_budget(monkeypatch):
    from stock_analysis import data

    captured = {}
    monkeypatch.setattr(
        data, "fetch_minute",
        lambda symbol, period, page_limit=None: captured.update(
            symbol=symbol, period=period, page_limit=page_limit,
        ),
    )
    frame = pd.DataFrame({"datetime": pd.to_datetime(["2026-12-14 15:00"])})
    monkeypatch.setattr(
        data, "fetch_stock_kline_page",
        lambda symbol, period, before=None, limit=500: (frame, False),
    )
    data.fetch_stock_kline_initial_page("600001", "60", limit=1000)
    assert captured == {
        "symbol": "600001", "period": "5", "page_limit": 12036,
    }



def test_weekly_cursor_excludes_the_entire_cursor_week():
    repository = FakeStockBars()
    cursor = pd.Timestamp("2026-12-18")
    _service(repository).fetch_page(
        "600001", "weekly", before=cursor, limit=10,
    )
    call = repository.calls[0]
    assert call[0] == "daily"
    assert call[3] == "2026-12-14"



def test_market_history_service_routes_asset_and_preserves_bond_native_bars():
    from application.services.stock_kline_history import MarketKlineHistoryService

    repository = FakeStockBars()
    service = MarketKlineHistoryService(
        repository,
        resample_minute=lambda frame, period: frame,
        resample_weekly=lambda frame: frame,
        asset="bond",
        merge_native_aggregates=True,
        weekly_cursor_mode="before_day",
        minute_source_limit=5000,
        daily_source_limit=5000,
    )
    rows, has_more = service.fetch_page(
        "127080", "15", before=pd.Timestamp("2026-12-01 12:00"), limit=10,
    )
    assert len(rows) == 10
    assert has_more is True
    # The base 5m query and legacy native 15m query are both required for bonds.
    assert [call[1:4] for call in repository.calls] == [
        ("bond", "127080", "5"),
        ("bond", "127080", "15"),
    ]
    assert all(call[5] <= 5000 for call in repository.calls)


def test_market_history_service_index_does_not_read_legacy_aggregate_bars():
    from application.services.stock_kline_history import MarketKlineHistoryService

    repository = FakeStockBars()
    service = MarketKlineHistoryService(
        repository,
        resample_minute=lambda frame, period: frame,
        resample_weekly=lambda frame: frame,
        asset="index",
    )
    service.fetch_page("000001", "30", limit=10)
    assert len(repository.calls) == 1
    assert repository.calls[0][1:4] == ("index", "000001", "5")


def test_market_history_service_preserves_asset_weekly_cursor_policies():
    from application.services.stock_kline_history import MarketKlineHistoryService

    cursor = pd.Timestamp("2026-12-18")
    stock_repo = FakeStockBars()
    MarketKlineHistoryService(
        stock_repo, lambda frame, period: frame, lambda frame: frame,
        asset="stock", weekly_cursor_mode="exclude_week",
    ).fetch_page("600001", "weekly", before=cursor, limit=5)
    bond_repo = FakeStockBars()
    MarketKlineHistoryService(
        bond_repo, lambda frame, period: frame, lambda frame: frame,
        asset="bond", weekly_cursor_mode="before_day",
    ).fetch_page("127080", "weekly", before=cursor, limit=5)
    assert stock_repo.calls[0][3] == "2026-12-14"
    assert bond_repo.calls[0][3] == "2026-12-18"
