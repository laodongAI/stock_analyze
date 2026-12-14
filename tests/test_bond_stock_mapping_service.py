from __future__ import annotations

import pandas as pd

from application.services.bond_stock_mapping import BondStockMappingService
from infrastructure.market_data.cache.json_bond_stock_mapping import (
    JsonBondStockMappingRepository,
)
from infrastructure.market_data.providers.akshare_bond_stock_mapping import (
    AkShareBondStockMappingProvider,
)


class FakeMappingRepository:
    def __init__(self):
        self.values = {}
        self.saved = []

    def get(self, code):
        return self.values.get(code)

    def save(self, code, mapping):
        self.values[code] = mapping
        self.saved.append((code, mapping))


class FakeMappingProvider:
    def __init__(self):
        self.calls = []

    def fetch_mapping(self, code):
        self.calls.append(code)
        return {"stock_code": "600001", "bond_name": "甲转债"}


def test_bond_stock_mapping_service_uses_cache_before_provider():
    repository = FakeMappingRepository()
    provider = FakeMappingProvider()
    service = BondStockMappingService(repository, provider)
    first = service.get("123001")
    second = service.get("123001")
    assert first == second == {
        "stock_code": "600001", "bond_name": "甲转债",
    }
    assert provider.calls == ["123001"]
    assert repository.saved == [("123001", first)]


def test_akshare_bond_stock_mapping_provider_maps_basic_info_fields():
    class FakeAkShare:
        def bond_zh_cov_info(self, **kwargs):
            assert kwargs == {"symbol": "123001", "indicator": "基本信息"}
            return pd.DataFrame([{
                "CONVERT_STOCK_CODE": "600001",
                "SECURITY_NAME_ABBR": "甲转债",
            }])

    result = AkShareBondStockMappingProvider(FakeAkShare()).fetch_mapping("123001")
    assert result == {"stock_code": "600001", "bond_name": "甲转债"}


def test_json_bond_stock_mapping_repository_round_trips_mapping(tmp_path):
    repository = JsonBondStockMappingRepository(str(tmp_path))
    assert repository.get("123001") is None
    repository.save(
        "123001", {"stock_code": "600001", "bond_name": "甲转债"},
    )
    assert repository.get("123001") == {
        "stock_code": "600001", "bond_name": "甲转债",
    }
