from __future__ import annotations

from application.ports.bond_profiles import BondProfileRepository
from application.services.bond_profile_sync import BondProfileSyncService
from infrastructure.market_data.providers import eastmoney_bond_profiles


class FakeBondProfileRepository:
    def __init__(self):
        self.rows = []
        self.calls = 0

    def upsert_bond_profiles(self, rows):
        self.calls += 1
        self.rows.extend(rows)

    def update_profile_industry(self, stock_code, industry):
        return None

    def upsert_industry_bulk(self, stock_industry):
        return None

    def profile_stats(self):
        return {
            "total": len(self.rows), "active": sum(
                row["status"] == "active" for row in self.rows
            ),
            "delisted": sum(
                row["status"] == "delisted" for row in self.rows
            ),
            "with_industry": 0,
        }


class FakeBondProfileProvider:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def fetch_page(self, page, page_size):
        self.calls.append((page, page_size))
        result = self.pages.get(page, {"result": {"data": [], "count": 0}})
        if isinstance(result, Exception):
            raise result
        return result


def test_bond_profile_sync_maps_static_fields_and_reports_complete_snapshot():
    repository = FakeBondProfileRepository()
    assert isinstance(repository, BondProfileRepository)
    provider = FakeBondProfileProvider({
        1: {"result": {
            "count": 2,
            "data": [
                {
                    "SECURITY_CODE": "123001", "SECURITY_NAME_ABBR": "甲转债",
                    "DELIST_DATE": "", "LISTING_DATE": "2020-01-02 00:00:00",
                    "EXPIRE_DATE": "2027-01-02 00:00:00", "RATING": "AA",
                    "ACTUAL_ISSUE_SCALE": 5, "COUPON_IR": 1.2,
                    "TRANSFER_PRICE": 10.5, "INITIAL_TRANSFER_PRICE": 11,
                    "CONVERT_STOCK_CODE": "600001",
                    "SECURITY_SHORT_NAME": "正股甲",
                },
                {
                    "SECURITY_CODE": "110001", "SECURITY_NAME_ABBR": "乙转债",
                    "DELIST_DATE": "2026-01-01 00:00:00",
                    "LISTING_DATE": "2019-01-02 00:00:00",
                    "EXPIRE_DATE": "2026-01-02 00:00:00", "RATING": "A+",
                    "ACTUAL_ISSUE_SCALE": 3, "COUPON_IR": 2,
                    "TRANSFER_PRICE": None, "INITIAL_TRANSFER_PRICE": 12,
                    "CONVERT_STOCK_CODE": None, "SECURITY_SHORT_NAME": None,
                },
            ],
        }},
        2: {"result": {"count": 2, "data": []}},
    })
    service = BondProfileSyncService(repository, provider, page_size=500)
    result = service.sync()

    assert provider.calls == [(1, 500), (2, 500)]
    assert result["sync_complete"] is True
    assert result["source_total"] == 2
    assert result["upserted"] == 2
    assert repository.rows[0]["code"] == "123001"
    assert repository.rows[0]["status"] == "active"
    assert repository.rows[0]["convert_price"] == 10.5
    assert repository.rows[0]["stock_code"] == "600001"
    assert repository.rows[1]["status"] == "delisted"
    assert repository.rows[1]["convert_price"] == 12
    assert repository.rows[1]["stock_code"] is None


def test_bond_profile_sync_skips_records_without_security_code_and_marks_incomplete():
    repository = FakeBondProfileRepository()
    provider = FakeBondProfileProvider({
        1: {"result": {
            "count": 2,
            "data": [
                {"SECURITY_CODE": None, "SECURITY_NAME_ABBR": "无代码"},
                {"SECURITY_CODE": "123001", "SECURITY_NAME_ABBR": "甲转债"},
            ],
        }},
    })
    result = BondProfileSyncService(
        repository, provider, max_pages=1,
    ).sync()
    assert result["upserted"] == 1
    assert result["source_total"] == 2
    assert result["sync_complete"] is False
    assert [row["code"] for row in repository.rows] == ["123001"]


def test_bond_profile_sync_keeps_partial_page_progress_when_provider_fails():
    repository = FakeBondProfileRepository()
    provider = FakeBondProfileProvider({
        1: {"result": {
            "count": 2,
            "data": [{"SECURITY_CODE": "123001", "SECURITY_NAME_ABBR": "甲转债"}],
        }},
        2: RuntimeError("network down"),
    })
    result = BondProfileSyncService(
        repository, provider, max_pages=3,
    ).sync()
    assert result["upserted"] == 1
    assert result["sync_complete"] is False
    assert provider.calls == [(1, 500), (2, 500)]



def test_eastmoney_bond_profile_provider_preserves_datacenter_query_contract(monkeypatch):
    calls = []
    monkeypatch.setattr(
        eastmoney_bond_profiles, "http_get_json",
        lambda url, params, timeout: (
            calls.append((url, params, timeout)) or {"result": {"data": []}}
        ),
    )
    result = eastmoney_bond_profiles.EastMoneyBondProfileProvider().fetch_page(
        3, 250,
    )
    assert result == {"result": {"data": []}}
    url, params, timeout = calls[0]
    assert url.endswith("/api/data/v1/get")
    assert params["reportName"] == "RPT_BOND_CB_LIST"
    assert params["pageNumber"] == "3"
    assert params["pageSize"] == "250"
    assert "TRANSFER_PRICE" in params["quoteColumns"]
    assert timeout == 20
