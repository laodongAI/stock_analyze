"""Read-only V1 database status projections."""
from __future__ import annotations

import json
import os
import sqlite3
from typing import Callable


class SQLiteV1StoreStatusRepository:
    def __init__(
        self, connection_factory: Callable[[], sqlite3.Connection],
        database_path: str, tick_retain_days: int = 100,
    ):
        self._connection_factory = connection_factory
        self.database_path = database_path
        self.tick_retain_days = tick_retain_days

    def tick_status(self) -> dict:
        row = self._connection_factory().execute(
            "SELECT state FROM sync_state WHERE name=?", ("market_tick",)
        ).fetchone()
        try:
            state = json.loads(row[0]) if row else {}
        except (TypeError, ValueError):
            state = {}
        return {
            "tick_last_ts": state.get("last_ts"),
            "tick_last_rows": state.get("last_rows", 0),
            "tick_total_rows": state.get("total_rows", 0),
            "tick_retain_days": self.tick_retain_days,
        }

    def status(self) -> dict:
        connection = self._connection_factory()

        def count(sql: str) -> int:
            return int(connection.execute(sql).fetchone()[0])

        return {
            "bonds": count("SELECT COUNT(*) FROM universe"),
            "mapped": count(
                "SELECT COUNT(*) FROM universe WHERE stock_code IS NOT NULL AND stock_code!=''"
            ),
            "industries": count(
                "SELECT COUNT(*) FROM universe WHERE industry IS NOT NULL AND industry!=''"
            ),
            "sectors": count(
                "SELECT COUNT(DISTINCT code) FROM daily_bar WHERE asset='sector'"
            ),
            "daily_bars": count("SELECT COUNT(*) FROM daily_bar"),
            "minute_bars": count("SELECT COUNT(*) FROM minute_bar"),
            "db_mb": round(os.path.getsize(self.database_path) / 1e6, 1)
                if os.path.exists(self.database_path) else 0,
            **self.tick_status(),
        }


__all__ = ["SQLiteV1StoreStatusRepository"]
