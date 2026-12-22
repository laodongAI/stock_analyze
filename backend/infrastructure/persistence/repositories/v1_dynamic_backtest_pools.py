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
            """SELECT p.code,ph.profile_json,ph.observed_at,ph.source,
                      COALESCE(db.close,mt.price) AS price,mt.amount,mt.premium,
                      mt.ts AS market_as_of,db.date AS bar_date
               FROM (
                 SELECT code FROM bond_profile
                 UNION
                 SELECT code FROM bond_profile_history
               ) p
               LEFT JOIN bond_profile_history ph ON ph.id=(
                 SELECT ph2.id FROM bond_profile_history ph2
                 WHERE ph2.code=p.code AND substr(ph2.observed_at,1,10)<=?
                 ORDER BY datetime(ph2.observed_at) DESC,ph2.id DESC LIMIT 1)
               LEFT JOIN daily_bar db ON db.asset='bond' AND db.code=p.code AND db.date=?
               LEFT JOIN market_tick mt ON mt.code=p.code AND mt.ts=(
                 SELECT MAX(mt2.ts) FROM market_tick mt2
                 WHERE mt2.code=p.code AND mt2.ts>=? AND mt2.ts<?)
               ORDER BY p.code""",
            (day.isoformat(), day.isoformat(), day_start, day_end),
        ).fetchall()

    def save_snapshot(
        self, pool_id: str, day: str, codes: list[str],
        filters: dict, metrics: dict,
        connection: sqlite3.Connection | None = None,
    ) -> str:
        captured_at = datetime.now().isoformat(timespec="seconds")
        codes_json = json.dumps(codes, ensure_ascii=False, separators=(",", ":"))
        filters_json = json.dumps(filters, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        metrics_json = json.dumps(metrics, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        values = (pool_id, day, captured_at, codes_json, "dynamic_eod", filters_json, metrics_json)
        sql = """INSERT OR IGNORE INTO backtest_universe_pool_snapshot
                 (pool_id,snapshot_date,captured_at,codes_json,source,filters_json,metrics_json)
                 VALUES(?,?,?,?,?,?,?)"""
        owned_connection = connection or self._conn()
        if connection is not None:
            owned_connection.execute(sql, values)
            row = owned_connection.execute(
                """SELECT captured_at,codes_json,source,filters_json,metrics_json
                   FROM backtest_universe_pool_snapshot WHERE pool_id=? AND snapshot_date=?""",
                (pool_id, day),
            ).fetchone()
        else:
            with owned_connection:
                owned_connection.execute(sql, values)
                row = owned_connection.execute(
                    """SELECT captured_at,codes_json,source,filters_json,metrics_json
                       FROM backtest_universe_pool_snapshot WHERE pool_id=? AND snapshot_date=?""",
                    (pool_id, day),
                ).fetchone()
        if row is None:
            raise RuntimeError("动态标的池快照写入后不可读取")
        try:
            actual = (json.loads(row[1]), row[2], json.loads(row[3]), json.loads(row[4]))
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise RuntimeError("已存在的动态标的池快照内容损坏") from exc
        expected = (list(codes), "dynamic_eod", dict(filters), dict(metrics))
        if actual != expected:
            raise ValueError("该日期的动态标的池快照已存在且内容不同，禁止覆盖历史快照")
        return str(row[0])


__all__ = ["SQLiteV1DynamicBacktestPoolRepository"]
