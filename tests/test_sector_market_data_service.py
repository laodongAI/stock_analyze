from datetime import date

import pandas as pd

from application.services.sector_market_data import SectorMarketDataService


def make_service(**overrides):
    calls = []
    frame = pd.DataFrame(columns=["date"])
    values = {
        "match_sector": lambda name: "电子" if name == "电子" else None,
        "board_map": lambda: {"电子": "BK0475"},
        "load_daily": lambda asset, code: frame,
        "last_trading_day": lambda: date(2026, 12, 14),
        "fetched_today": lambda key: False,
        "merge_daily": lambda *args: calls.append(("merge", args)),
        "mark_fetched": lambda key: calls.append(("mark", key)),
        "em_get_json": lambda *args, **kwargs: {"data": {"klines": []}},
        "normalize_ohlc": lambda value, field: value,
        "accumulate_minute": lambda *args, **kwargs: calls.append(("minute", args)) or pd.DataFrame(),
        "em_trends": lambda secid: pd.DataFrame({"datetime": pd.to_datetime(["2026-12-14 09:30"])}),
        "em_kline": lambda *args, **kwargs: pd.DataFrame(),
        "ut_trends": "test-ut",
        "logger": type("Logger", (), {"warning": lambda *args: None})(),
    }
    values.update(overrides)
    return SectorMarketDataService(**values), calls


def test_sector_minute_uses_local_accumulator_and_asset_identity():
    service, calls = make_service()
    service.fetch_minute("电子", "5")
    assert calls[0][0] == "minute"
    assert calls[0][1][:3] == ("sector", "电子", "5")


def test_unknown_sector_returns_empty_without_network():
    service, calls = make_service(match_sector=lambda _: None)
    assert service.fetch_minute("未知").empty
    assert service.fetch_daily("未知").empty
    assert calls == []


def test_sector_daily_skips_network_when_local_data_is_current():
    current = pd.DataFrame({"date": [pd.Timestamp("2026-12-14")]})
    service, calls = make_service(load_daily=lambda *_: current)
    result = service.fetch_daily("电子")
    pd.testing.assert_frame_equal(result, current)
    assert calls == []


def test_sector_daily_incremental_fetch_merges_and_marks():
    frames = iter([pd.DataFrame(), pd.DataFrame({"date": [pd.Timestamp("2026-12-14")]})])
    service, calls = make_service(
        load_daily=lambda *_: next(frames),
        em_get_json=lambda *_: {"data": {"klines": ["2026-12-14,1,2,3,1,100"]}},
    )
    service.fetch_daily("电子")
    assert calls[0][0] == "merge"
    assert calls[1] == ("mark", "sector_电子")


def test_sector_daily_keeps_local_data_when_incremental_fetch_fails():
    old = pd.DataFrame({"date": [pd.Timestamp("2026-12-11")]})
    service, calls = make_service(
        load_daily=lambda *_: old,
        fetched_today=lambda _: False,
        em_get_json=lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("offline")),
    )
    result = service.fetch_daily("电子")
    pd.testing.assert_frame_equal(result, old)
    assert calls == []


def test_empty_sector_response_can_retry():
    old = pd.DataFrame({"date": [pd.Timestamp("2026-12-11")]})
    service, calls = make_service(load_daily=lambda *_: old)
    assert service.fetch_daily("电子") is old
    assert calls == []
