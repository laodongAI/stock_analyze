from __future__ import annotations

from application.services.stock_industry_sync import StockIndustrySyncService
from infrastructure.market_data.providers.eastmoney_stock_industry import EastMoneyStockIndustryProvider


class FakeIndustryMapping:
    def __init__(self, values=None):
        self.values = dict(values or {})
        self.saved = []

    def load_mapping(self):
        return dict(self.values)

    def save_mapping(self, mapping):
        self.values = dict(mapping)
        self.saved.append(dict(mapping))


class FakeProfileRepository:
    def __init__(self):
        self.updated = []
        self.bulk = []

    def upsert_bond_profiles(self, rows):
        return None

    def profile_stats(self):
        return {"total": 0, "active": 0, "delisted": 0, "with_industry": 0}

    def update_profile_industry(self, stock_code, industry):
        self.updated.append((stock_code, industry))

    def upsert_industry_bulk(self, stock_industry):
        self.bulk.append(dict(stock_industry))


class FakeIndustryProvider:
    def __init__(self, values=None, error_codes=None):
        self.values = values or {}
        self.error_codes = set(error_codes or [])
        self.calls = []

    def fetch_industry(self, stock_code):
        self.calls.append(stock_code)
        if stock_code in self.error_codes:
            raise RuntimeError("F10 unavailable")
        return self.values.get(stock_code, "未知")


def test_stock_industry_sync_is_limited_to_active_bond_linked_stock_scope():
    mapping = FakeIndustryMapping({"999999": "不应保留"})
    profiles = FakeProfileRepository()
    provider = FakeIndustryProvider({"000001": "软件开发"})
    service = StockIndustrySyncService(
        scope_provider=lambda: {
            "bond_count": 2,
            "stock_codes": {"600001", "000001"},
            "stock_industries": {"600001": "银行"},
        },
        industry_provider=provider,
        mapping_repository=mapping,
        profile_repository=profiles,
    )

    changed = service.sync()
    assert changed == 1
    assert provider.calls == ["000001"]
    assert mapping.values == {
        "600001": "银行", "000001": "软件开发",
    }
    assert profiles.bulk == [mapping.values]
    assert profiles.updated == [("000001", "软件开发")]


def test_stock_industry_lookup_caches_unknown_and_updates_profile():
    mapping = FakeIndustryMapping()
    profiles = FakeProfileRepository()
    provider = FakeIndustryProvider(error_codes={"600001"})
    service = StockIndustrySyncService(
        scope_provider=lambda: {},
        industry_provider=provider,
        mapping_repository=mapping,
        profile_repository=profiles,
    )
    assert service.fetch_one("600001") == "未知"
    assert service.fetch_one("600001") == "未知"
    assert provider.calls == ["600001"]
    assert mapping.values == {"600001": "未知"}
    assert profiles.updated == [("600001", "未知")]



def test_eastmoney_stock_industry_provider_maps_exchange_prefix_and_field():
    calls = []
    provider = EastMoneyStockIndustryProvider(
        lambda url, **kwargs: (
            calls.append((url, kwargs))
            or {"jbzl": [{"INDUSTRYCSRC1": "制造业-专用设备制造业"}]}
        )
    )
    assert provider.fetch_industry("430047") == "制造业-专用设备制造业"
    assert calls[0][1]["params"] == {"code": "BJ430047"}
    assert calls[0][1]["timeout"] == 15
