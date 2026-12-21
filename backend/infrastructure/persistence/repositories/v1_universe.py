"""SQLite repository for the V1 convertible-bond universe and fetch markers."""
from __future__ import annotations

import sqlite3
from datetime import date
from hashlib import sha256
import json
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
        """Update the current universe and append one immutable daily membership snapshot.

        Snapshots start at the first successful call after this migration. Existing
        mutable universe rows are deliberately not backfilled into earlier dates.
        """
        normalized = sorted(
            [
                (
                    str(row[0]), str(row[1]), str(row[2] or ""),
                    str(row[3] or ""), None if row[4] is None else str(row[4]),
                    None if row[5] is None else float(row[5]), str(row[6]),
                )
                for row in rows
            ],
            key=lambda item: item[0],
        )
        codes = [row[0] for row in normalized]
        if len(codes) != len(set(codes)):
            raise ValueError("universe snapshot contains duplicate bond codes")
        payload = json.dumps(
            normalized, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
        )
        content_sha256 = sha256(payload.encode("utf-8")).hexdigest()
        snapshot_id = sha256(
            (str(snapshot_date) + "|" + content_sha256).encode("utf-8")
        ).hexdigest()
        captured_at = max((row[6] for row in normalized), default=f"{snapshot_date}T00:00:00")
        with self._conn() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS universe_snapshot_history (
                    snapshot_date TEXT PRIMARY KEY,
                    snapshot_id TEXT NOT NULL UNIQUE,
                    captured_at TEXT NOT NULL,
                    member_count INTEGER NOT NULL,
                    content_sha256 TEXT NOT NULL,
                    schema_version INTEGER NOT NULL DEFAULT 1
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS universe_member_snapshot (
                    snapshot_date TEXT NOT NULL,
                    code TEXT NOT NULL,
                    name TEXT NOT NULL,
                    stock_code TEXT NOT NULL,
                    stock_name TEXT NOT NULL,
                    industry TEXT,
                    convert_price REAL,
                    observed_at TEXT NOT NULL,
                    PRIMARY KEY(snapshot_date, code),
                    FOREIGN KEY(snapshot_date)
                        REFERENCES universe_snapshot_history(snapshot_date)
                )
            """)
            connection.executemany(
                """INSERT INTO universe VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(code) DO UPDATE SET name=excluded.name,
                     stock_code=excluded.stock_code, stock_name=excluded.stock_name,
                     convert_price=excluded.convert_price, updated_at=excluded.updated_at,
                     industry=COALESCE(universe.industry, excluded.industry)""",
                normalized,
            )
            # A date is immutable once captured. A second sync on the same day may
            # refresh the mutable current table, but it cannot rewrite the snapshot.
            connection.execute(
                """INSERT OR IGNORE INTO universe_snapshot_history
                   (snapshot_date,snapshot_id,captured_at,member_count,content_sha256,schema_version)
                   VALUES (?,?,?,?,?,1)""",
                (snapshot_date, snapshot_id, captured_at, len(normalized), content_sha256),
            )
            connection.executemany(
                """INSERT OR IGNORE INTO universe_member_snapshot
                   (snapshot_date,code,name,stock_code,stock_name,industry,convert_price,observed_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                [(snapshot_date, *row) for row in normalized],
            )
            connection.execute(
                "INSERT OR IGNORE INTO universe_snapshot VALUES (?,?)",
                (snapshot_date, len(normalized)),
            )

    def load_snapshot_as_of(self, as_of: str) -> dict | None:
        """Load the latest captured daily membership snapshot not after as_of."""
        with self._conn() as connection:
            try:
                header = connection.execute(
                    """SELECT snapshot_date,snapshot_id,captured_at,member_count,
                              content_sha256,schema_version
                       FROM universe_snapshot_history
                       WHERE snapshot_date<=? ORDER BY snapshot_date DESC LIMIT 1""",
                    (str(as_of)[:10],),
                ).fetchone()
            except sqlite3.OperationalError as exc:
                if "no such table" in str(exc).lower():
                    return None
                raise
            if header is None:
                return None
            members = connection.execute(
                """SELECT code,name,stock_code,stock_name,industry,convert_price,observed_at
                   FROM universe_member_snapshot WHERE snapshot_date=? ORDER BY code""",
                (header["snapshot_date"] if isinstance(header, sqlite3.Row) else header[0],),
            ).fetchall()
        snapshot_date = header["snapshot_date"] if isinstance(header, sqlite3.Row) else header[0]
        expected_count = header["member_count"] if isinstance(header, sqlite3.Row) else header[3]
        expected_hash = header["content_sha256"] if isinstance(header, sqlite3.Row) else header[4]
        canonical_members = [
            (
                str(row["code"] if isinstance(row, sqlite3.Row) else row[0]),
                str(row["name"] if isinstance(row, sqlite3.Row) else row[1]),
                str(row["stock_code"] if isinstance(row, sqlite3.Row) else row[2]),
                str(row["stock_name"] if isinstance(row, sqlite3.Row) else row[3]),
                row["industry"] if isinstance(row, sqlite3.Row) else row[4],
                row["convert_price"] if isinstance(row, sqlite3.Row) else row[5],
                str(row["observed_at"] if isinstance(row, sqlite3.Row) else row[6]),
            )
            for row in members
        ]
        actual_hash = sha256(json.dumps(
            canonical_members, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")).hexdigest()
        if len(members) != expected_count or actual_hash != expected_hash:
            raise RuntimeError("universe membership snapshot integrity check failed")
        return {
            "snapshot_date": snapshot_date,
            "snapshot_id": header["snapshot_id"] if isinstance(header, sqlite3.Row) else header[1],
            "captured_at": header["captured_at"] if isinstance(header, sqlite3.Row) else header[2],
            "member_count": header["member_count"] if isinstance(header, sqlite3.Row) else header[3],
            "content_sha256": header["content_sha256"] if isinstance(header, sqlite3.Row) else header[4],
            "schema_version": header["schema_version"] if isinstance(header, sqlite3.Row) else header[5],
            "members": [dict(row) if isinstance(row, sqlite3.Row) else {
                "code": row[0], "name": row[1], "stock_code": row[2],
                "stock_name": row[3], "industry": row[4],
                "convert_price": row[5], "observed_at": row[6],
            } for row in members],
            "is_exact_date": snapshot_date == str(as_of)[:10],
            "historical_backfill_available": False,
        }

    def load_universe(self) -> pd.DataFrame:
        return pd.read_sql_query("SELECT * FROM universe", self._conn())

    def set_industry(self, stock_code: str, industry: str) -> None:
        with self._conn() as connection:
            connection.execute(
                "UPDATE universe SET industry=? WHERE stock_code=?",
                (industry, stock_code),
            )


__all__ = ["SQLiteV1UniverseRepository"]
