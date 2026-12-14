"""SQLite repository for the V1 convertible-bond universe and fetch markers."""
from __future__ import annotations

import sqlite3
from datetime import date
from typing import Callable

import pandas as pd


class SQLiteV1UniverseRepository:
    """Persistence adapter for the existing universe/fetch_log tables."""

    def __init__(self, connection_factory: Callable[[], sqlite3.Connection]):
        self._connection_factory = connection_factory

    def _conn(self) -> sqlite3.Connection:
        return self._connection_factory()

    def fetched_today(self, key: str) -> bool:
        row = self._conn().execute(
            "SELECT last_date FROM fetch_log WHERE key=?", (key,)
        ).fetchone()
        return bool(row and row[0] == date.today().isoformat())

    def mark_fetched(self, key: str) -> None:
        with self._conn() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO fetch_log VALUES (?,?)",
                (key, date.today().isoformat()),
            )

    def upsert_universe(self, rows: list[tuple], snapshot_date: str) -> None:
        with self._conn() as connection:
            connection.executemany(
                """INSERT INTO universe VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(code) DO UPDATE SET name=excluded.name,
                     stock_code=excluded.stock_code, stock_name=excluded.stock_name,
                     convert_price=excluded.convert_price, updated_at=excluded.updated_at,
                     industry=COALESCE(universe.industry, excluded.industry)""",
                rows,
            )
            connection.execute(
                "INSERT OR REPLACE INTO universe_snapshot VALUES (?,?)",
                (snapshot_date, len(rows)),
            )

    def load_universe(self) -> pd.DataFrame:
        return pd.read_sql_query("SELECT * FROM universe", self._conn())

    def set_industry(self, stock_code: str, industry: str) -> None:
        with self._conn() as connection:
            connection.execute(
                "UPDATE universe SET industry=? WHERE stock_code=?",
                (industry, stock_code),
            )


__all__ = ["SQLiteV1UniverseRepository"]
