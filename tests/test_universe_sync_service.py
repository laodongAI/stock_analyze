from __future__ import annotations

import json
from datetime import date, datetime

import pandas as pd

from application.ports.universe import UniverseRepository
from application.services.universe_sync import UniverseSyncService
from infrastructure.market_data.cache.json_industry_mapping import JsonIndustryMappingRepository


class FakeUniverseRepository:
    def __init__(self, fetched=False):
        self.fetched = fetched
        self.rows = None
        self.snapshot_date = None
        self.marked = []

    def fetched_today(self, key):
        return self.fetched

    def mark_fetched(self, key):
        self.fetched = True
        self.marked.append(key)

    def upsert_universe(self, rows, snapshot_date):
        self.rows = rows
        self.snapshot_date = snapshot_date

    def load_universe(self):
        return pd.DataFrame()

    def load_snapshot_as_of(self, as_of):
        return None


def test_universe_sync_maps_industries_and_persists_once(tmp_path):
    (tmp_path / "stock_industry.json").write_text(
        json.dumps({"600001": "电子"}, ensure_ascii=False), encoding="utf-8",
    )
    repository = FakeUniverseRepository()
    assert isinstance(repository, UniverseRepository)
    service = UniverseSyncService(
        repository, JsonIndustryMappingRepository(str(tmp_path)),
        now=lambda: datetime(2026, 12, 14, 15, 1, 2),
        today=lambda: date(2026, 12, 14),
    )
    frame = pd.DataFrame([
        {
            "code": "123001", "name": "转债甲", "stock_code": "600001",
            "stock_name": "正股甲", "convert_price": 10.5,
        },
        {
            "code": "123002", "name": "转债乙", "stock_code": "000001",
            "stock_name": "正股乙", "convert_price": None,
        },
    ])
    service.save(frame)
    assert repository.snapshot_date == "2026-12-14"
    assert repository.rows == [
        ("123001", "转债甲", "600001", "正股甲", "电子", 10.5, "2026-12-14T15:01:02+08:00"),
        ("123002", "转债乙", "000001", "正股乙", None, None, "2026-12-14T15:01:02"),
    ]
    assert repository.marked == ["universe"]
    service.save(frame)
    assert repository.marked == ["universe"]


def test_universe_sync_does_not_write_when_daily_fetch_marker_exists(tmp_path):
    repository = FakeUniverseRepository(fetched=True)
    service = UniverseSyncService(
        repository, JsonIndustryMappingRepository(str(tmp_path)),
    )
    service.save(pd.DataFrame([{"code": "123001", "name": "转债甲"}]))
    assert repository.rows is None
    assert repository.marked == []
