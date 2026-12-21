"""Application use case for persisting the daily convertible-bond universe."""
from __future__ import annotations

from datetime import date, datetime
from typing import Callable
from zoneinfo import ZoneInfo

import pandas as pd

EXCHANGE_TZ = ZoneInfo("Asia/Shanghai")

from application.ports.industry_mapping import IndustryMappingRepository
from application.ports.universe import UniverseRepository


class UniverseSyncService:
    def __init__(
        self,
        repository: UniverseRepository,
        industry_mapping: IndustryMappingRepository,
        now: Callable[[], datetime] | None = None,
        today: Callable[[], date] | None = None,
    ):
        self.repository = repository
        self.industry_mapping = industry_mapping
        self.now = now or datetime.now
        self.today = today or date.today

    def save(self, frame: pd.DataFrame) -> None:
        if self.repository.fetched_today("universe"):
            return
        industries = self.industry_mapping.load_mapping()
        captured_at = self.now()
        if captured_at.tzinfo is None or captured_at.utcoffset() is None:
            captured_at = captured_at.replace(tzinfo=EXCHANGE_TZ)
        else:
            captured_at = captured_at.astimezone(EXCHANGE_TZ)
        updated_at = captured_at.isoformat(timespec="seconds")
        rows = [
            (
                str(row["code"]), str(row["name"]),
                str(row.get("stock_code") or ""),
                str(row.get("stock_name") or ""),
                industries.get(str(row.get("stock_code") or "")),
                None if pd.isna(row.get("convert_price"))
                else float(row["convert_price"]),
                updated_at,
            )
            for _, row in frame.iterrows()
        ]
        self.repository.upsert_universe(rows, self.today().isoformat())
        self.repository.mark_fetched("universe")


__all__ = ["UniverseSyncService"]
