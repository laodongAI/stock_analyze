"""Persistence adapter for V1 dynamic backtest-pool rules and snapshots."""
from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import date, datetime, timedelta
from typing import Callable


class SQLiteV1DynamicBacktestPoolRepository:
    def __init__(self, connection_factory: Callable[[], sqlite3.Connection]):
        self._connection_factory = connection_factory

    def _conn(self):
        return self._connection_factory()

    def save_rule(self, name: str, filters: dict, pool_id: str | None = None) -> dict:
        now = datetime.now().isoformat(timespec="seconds")
        pool_id = pool_id or uuid.uuid4().hex
        with self._conn() as connection:
            exists = connection.execute(
                "SELECT created_at FROM backtest_universe_pool WHERE id=?",
                (pool_id,),
            ).fetchone()
            created_at = exists[0] if exists else now
            try:
                connection.execute(
                    """INSERT INTO backtest_universe_pool
                       (id,name,pool_type,codes_json,filters_json,created_at,updated_at)
                       VALUES(?,?,'dynamic','[]',?,?,?)
                       ON CONFLICT(id) DO UPDATE SET name=excluded.name,
                         pool_type='dynamic',filters_json=excluded.filters_json,
                         updated_at=excluded.updated_at""",
                    (pool_id, name, json.dumps(filters, ensure_ascii=False),
                     created_at, now),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("标的池名称已存在，请更换名称") from exc
        return self.get_rule(pool_id)

    def get_rule(self, pool_id: str, connection: sqlite3.Connection | None = None) -> dict | None:
        row = (connection or self._conn()).execute(
            "SELECT id,name,pool_type,filters_json FROM backtest_universe_pool WHERE id=?",
            (pool_id,),
        ).fetchone()
        if not row:
            return None
        return {
            "id": row[0], "name": row[1], "pool_type": row[2],
            "filters": json.loads(row[3] or "{}"),
        }

    def list_rule_ids(self) -> list[str]:
        return [row[0] for row in self._conn().execute(
            "SELECT id FROM backtest_universe_pool WHERE pool_type='dynamic' ORDER BY id"
        ).fetchall()]

    def load_candidates(self, day: date, connection: sqlite3.Connection | None = None) -> list[tuple]:
        day_start = day.isoformat() + " 00:00:00"
        day_end = (day + timedelta(days=1)).isoformat() + " 00:00:00"
        return (connection or self._conn()).execute(
            """SELECT p.code,p.name,p.status,p.listing_date,p.delist_date,p.expire_date,
                      p.rating,p.issue_scale,
                      COALESCE(db.close,mt.price) AS price,mt.amount,mt.premium,
                      mt.ts AS market_as_of,db.date AS bar_date
               FROM bond_profile p
               LEFT JOIN daily_bar db ON db.asset='bond' AND db.code=p.code AND db.date=?
               LEFT JOIN market_tick mt ON mt.code=p.code AND mt.ts=(
                 SELECT MAX(mt2.ts) FROM market_tick mt2
                 WHERE mt2.code=p.code AND mt2.ts>=? AND mt2.ts<?)
               WHERE (p.status!='delisted' OR p.delist_date IS NOT NULL)
                 AND (p.listing_date IS NULL OR p.listing_date<=?)
                 AND (p.delist_date IS NULL OR p.delist_date>?)
                 AND (p.expire_date IS NULL OR p.expire_date>=?)
               ORDER BY p.code""",
            (day.isoformat(), day_start, day_end,
             day.isoformat(), day.isoformat(), day.isoformat()),
        ).fetchall()

    def save_snapshot(
        self, pool_id: str, day: str, codes: list[str],
        filters: dict, metrics: dict,
        connection: sqlite3.Connection | None = None,
    ) -> str:
        captured_at = datetime.now().isoformat(timespec="seconds")
        values = (
            pool_id, day, captured_at, json.dumps(codes, ensure_ascii=False),
            "dynamic_eod", json.dumps(filters, ensure_ascii=False),
            json.dumps(metrics, ensure_ascii=False),
        )
        sql = """INSERT OR REPLACE INTO backtest_universe_pool_snapshot
                 (pool_id,snapshot_date,captured_at,codes_json,source,filters_json,metrics_json)
                 VALUES(?,?,?,?,?,?,?)"""
        if connection is not None:
            connection.execute(sql, values)
        else:
            with self._conn() as owned_connection:
                owned_connection.execute(sql, values)
        return captured_at


__all__ = ["SQLiteV1DynamicBacktestPoolRepository"]
