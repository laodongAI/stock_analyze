from __future__ import annotations

import pandas as pd

from stock_analysis import bonds


class FakeService:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def sync(self):
        self.calls.append(("sync",))
        return self.result

    def fetch_one(self, *args):
        self.calls.append(("fetch_one", args))
        return self.result

    def get(self, *args):
        self.calls.append(("get", args))
        return self.result

    def fetch_daily(self, *args):
        self.calls.append(("fetch_daily", args))
        return self.result

    def fetch_minute(self, *args):
        self.calls.append(("fetch_minute", args))
        return self.result


def test_bond_profile_and_industry_compatibility_facades_delegate_without_shape_change(monkeypatch):
    profile_result = {"total": 2, "upserted": 2, "sync_complete": True}
    profile = FakeService(profile_result)
    industry = FakeService(3)
    monkeypatch.setattr(bonds, "_get_bond_profile_sync_service", lambda: profile)
    monkeypatch.setattr(bonds, "_get_stock_industry_sync_service", lambda: industry)

    assert bonds.sync_bond_profiles() == profile_result
    assert bonds.sync_stock_industries() == 3
    assert profile.calls == [("sync",)]
    assert industry.calls == [("sync",)]


def test_stock_industry_single_lookup_keeps_legacy_code_argument(monkeypatch):
    service = FakeService("软件开发")
    monkeypatch.setattr(bonds, "_get_stock_industry_sync_service", lambda: service)

    assert bonds.fetch_stock_industry("600001") == "软件开发"
    assert service.calls == [("fetch_one", ("600001",))]


def test_sector_market_compatibility_facades_preserve_asset_and_period(monkeypatch):
    daily = pd.DataFrame({"date": [pd.Timestamp("2026-12-14")]})
    minute = pd.DataFrame({"datetime": [pd.Timestamp("2026-12-14 09:30")]})
    service = FakeService(daily)
    monkeypatch.setattr(bonds, "_get_sector_market_data_service", lambda: service)

    assert bonds.fetch_sector_daily("电子") is daily
    assert service.calls == [("fetch_daily", ("电子",))]

    service.result = minute
    assert bonds.fetch_sector_minute("电子", "5") is minute
    assert service.calls[-1] == ("fetch_minute", ("电子", "5"))


def test_bond_stock_mapping_compatibility_facade_preserves_mapping_shape(monkeypatch):
    expected = {"stock_code": "600001", "bond_name": "甲转债"}
    service = FakeService(expected)
    monkeypatch.setattr(bonds, "_get_bond_stock_mapping_service", lambda: service)

    assert bonds.bond_stock_mapping("123001") == expected
    assert service.calls == [("get", ("123001",))]


def test_index_daily_compatibility_facade_delegates_to_shared_history_service(
    monkeypatch, tmp_path,
):
    expected = pd.DataFrame({"date": [pd.Timestamp("2026-12-14")]})

    class IndexHistoryService:
        def __init__(self):
            self.calls = []

        def fetch_history(self, code):
            self.calls.append(code)
            return expected

    service = IndexHistoryService()
    monkeypatch.setattr(bonds.store, "load_daily", lambda *_args: pd.DataFrame())
    monkeypatch.setattr(bonds, "CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(bonds, "_get_index_daily_history_service", lambda: service)

    assert bonds.fetch_index_daily("000001") is expected
    assert service.calls == ["000001"]
