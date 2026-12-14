"""Application use case for persisting the daily convertible-bond universe."""
from __future__ import annotations

import json
import os
from datetime import date, datetime
from typing import Callable

import pandas as pd

from application.ports.universe import UniverseRepository


class UniverseSyncService:
    def __init__(
        self,
        repository: UniverseRepository,
        cache_dir: str,
        now: Callable[[], datetime] | None = None,
        today: Callable[[], date] | None = None,
    ):
        self.repository = repository
        self.cache_dir = cache_dir
        self.now = now or datetime.now
        self.today = today or date.today

    def save(self, frame: pd.DataFrame) -> None:
        if self.repository.fetched_today("universe"):
            return
        industry_path = os.path.join(self.cache_dir, "stock_industry.json")
        industries = {}
        if os.path.exists(industry_path):
            with open(industry_path, encoding="utf-8") as source:
                industries = json.load(source)
        updated_at = self.now().isoformat(timespec="seconds")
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
