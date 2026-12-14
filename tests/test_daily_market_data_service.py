from __future__ import annotations

import pandas as pd

from application.services.daily_market_data import DailyMarketDataService
from infrastructure.market_data.cache.csv_daily_history import CsvDailyHistoryCache


def _frame(dates, volumes=None):
    size = len(dates)
    return pd.DataFrame({
        "date": pd.to_datetime(dates),
        "open": [10.0] * size, "high": [11.0] * size,
        "low": [9.0] * size, "close": [10.5] * size,
        "volume": volumes or [1000.0] * size,
    })


def _service(tmp_path, **overrides):
    calls = []
    def retry(fn, **kwargs):
        calls.append(kwargs.get("source"))
        return fn()
    defaults = {
        "cache": CsvDailyHistoryCache(str(tmp_path)),
        "eastmoney_daily": lambda symbol, start, end: _frame(["2026-12-11"]),
        "sina_daily": lambda symbol: _frame(["2026-12-10", "2026-12-11", "2026-12-14"]),
        "index_daily": lambda: _frame(["2026-12-10", "2026-12-14"]),
        "eastmoney_stock_daily": lambda symbol: _frame(["2026-12-14"]),
        "sina_stock_daily": lambda symbol: _frame(["2026-12-14"]),
        "tencent_stock_daily": lambda symbol: _frame(["2026-12-14"]),
        "retry_call": retry,
        "normalizer": lambda frame, column: frame.assign(**{
            column: pd.to_datetime(frame[column])
        }).reset_index(drop=True),
        "eastmoney_source": "eastmoney",
        "sina_source": "sina",
    }
    defaults.update(overrides)
    return DailyMarketDataService(**defaults), calls


def test_fetch_daily_uses_eastmoney_and_persists_legacy_cache(tmp_path):
    service, calls = _service(tmp_path)
    frame = service.fetch_daily("600001", "20261211", "20261214")
    assert len(frame) == 1
    assert calls == ["eastmoney"]
    cached, _ = _service(
        tmp_path,
        eastmoney_daily=lambda *args: (_ for _ in ()).throw(AssertionError("cache expected")),
    )
    loaded = cached.fetch_daily("600001", "20261211", "20261214")
    assert len(loaded) == 1


def test_fetch_daily_falls_back_to_sina_and_applies_requested_window(tmp_path):
    service, calls = _service(
        tmp_path,
        eastmoney_daily=lambda *args: (_ for _ in ()).throw(RuntimeError("eastmoney blocked")),
    )
    frame = service.fetch_daily("600001", "20261211", "20261214", use_cache=False)
    assert frame["date"].dt.strftime("%Y-%m-%d").tolist() == [
        "2026-12-11", "2026-12-14",
    ]
    assert calls == ["eastmoney", None]


def test_stock_daily_fallback_chain_and_sina_volume_unit_conversion(tmp_path):
    service, calls = _service(
        tmp_path,
        eastmoney_stock_daily=lambda symbol: (_ for _ in ()).throw(RuntimeError("EM down")),
        sina_stock_daily=lambda symbol: (_ for _ in ()).throw(RuntimeError("Sina down")),
        tencent_stock_daily=lambda symbol: _frame(["2026-12-14"], [1200.0]),
    )
    frame = service.stock_daily("600001")
    assert frame.iloc[0]["volume"] == 1200.0

    sina_service, sina_calls = _service(
        tmp_path, sina_stock_daily=lambda symbol: _frame(["2026-12-14"], [1200.0]),
    )
    sina = sina_service.stock_daily_sina("600001")
    assert sina.iloc[0]["volume"] == 12.0
    assert sina_calls == ["sina"]


def test_index_daily_is_filtered_and_cached(tmp_path):
    service, calls = _service(tmp_path)
    frame = service.fetch_index_daily("20261211", "20261214")
    assert frame["date"].dt.strftime("%Y-%m-%d").tolist() == ["2026-12-14"]
    assert calls == [None]
