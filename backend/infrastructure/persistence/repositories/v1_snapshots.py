"""SQLite repositories for V1 market and selection snapshots."""
from __future__ import annotations

import io
import json
import logging
import sqlite3
from datetime import datetime
from typing import Callable

import pandas as pd


class SQLiteV1SnapshotRepository:
    """Persistence adapter for existing V1 snapshot and selection_snapshot tables."""

    def __init__(
        self, connection_factory: Callable[[], sqlite3.Connection],
        logger: logging.Logger | None = None,
    ):
        self._connection_factory = connection_factory
        self.log = logger or logging.getLogger(__name__)

    def _conn(self) -> sqlite3.Connection:
        return self._connection_factory()

    def save_snapshot(self, name: str, df: pd.DataFrame):
        """把一次成功抓取的全量结果落库（审计 B5/B9）：盘外直接读它，不走网络；
        updated_at 同时作为接口 as_of 的来源，让前端能区分实时与陈旧数据。"""
        if df is None or df.empty:
            return
        payload = df.to_json(orient="split", date_format="iso", double_precision=10)
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO snapshot VALUES (?,?,?)",
                      (name, payload, datetime.now().isoformat(timespec="seconds")))
    
    
    def load_snapshot(self, name: str) -> tuple[pd.DataFrame, str | None]:
        """读最近一次落库的全量结果，返回 (DataFrame, updated_at)；无沉淀返回 (空表, None)。"""
        row = self._conn().execute("SELECT payload, updated_at FROM snapshot WHERE name=?", (name,)).fetchone()
        if not row:
            return pd.DataFrame(), None
        try:
            # Identifier columns such as bond codes are numeric-looking strings;
            # dtype inference would silently turn "123001" into integer 123001.
            return pd.read_json(
                io.StringIO(row[0]), orient="split", convert_dates=False, dtype=False,
            ), row[1]
        except ValueError as exc:
            self.log.warning("快照 %s 解析失败，按无沉淀处理：%s", name, exc)
            return pd.DataFrame(), None
    
    
    def snapshot_age(self, name: str) -> float | None:
        """快照年龄（秒，审计 B9）；无沉淀返回 None。"""
        row = self._conn().execute("SELECT updated_at FROM snapshot WHERE name=?", (name,)).fetchone()
        if not row:
            return None
        return round((datetime.now() - datetime.fromisoformat(row[0])).total_seconds(), 1)
    
    
    
    def save_selection_snapshot(self, snapshot_date: str, profile: str, capture_phase: str,
                                captured_at: str, source_as_of: str | None,
                                macro: dict, weights: dict, rows: list) -> bool:
        """保存选券历史快照；同日/模式/阶段只保留首次观测，避免刷新覆盖历史。"""
        if capture_phase not in ("intraday", "post_close"):
            raise ValueError("选券快照阶段仅支持 intraday/post_close")
        if not rows:
            return False
        values = (
            snapshot_date, profile, capture_phase, captured_at, source_as_of,
            json.dumps(macro or {}, ensure_ascii=False, default=str, allow_nan=False),
            json.dumps(weights or {}, ensure_ascii=False, default=str, allow_nan=False),
            json.dumps(rows, ensure_ascii=False, default=str, allow_nan=False),
        )
        with self._conn() as conn:
            cur = conn.execute(
                """INSERT OR IGNORE INTO selection_snapshot
                   (snapshot_date,profile,capture_phase,captured_at,source_as_of,
                    macro_json,weights_json,rows_json)
                   VALUES (?,?,?,?,?,?,?,?)""", values)
            return cur.rowcount == 1
    
    
    def list_selection_snapshots(self, start_date: str | None = None,
                                 end_date: str | None = None,
                                 profile: str | None = None,
                                 limit: int = 100) -> list[dict]:
        """按时间倒序读取选券历史快照；不触发行情抓取。"""
        limit = max(1, min(int(limit), 500))
        clauses, params = [], []
        if start_date:
            clauses.append("snapshot_date >= ?")
            params.append(start_date)
        if end_date:
            clauses.append("snapshot_date <= ?")
            params.append(end_date)
        if profile:
            clauses.append("profile = ?")
            params.append(profile)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self._conn().execute(
            """SELECT snapshot_date,profile,capture_phase,captured_at,source_as_of,
                      macro_json,weights_json,rows_json
               FROM selection_snapshot""" + where +
            " ORDER BY captured_at DESC LIMIT ?", (*params, limit)).fetchall()
        return [{
            "snapshot_date": row[0], "profile": row[1],
            "capture_phase": row[2], "captured_at": row[3],
            "source_as_of": row[4], "macro": json.loads(row[5]),
            "weights": json.loads(row[6]), "rows": json.loads(row[7]),
        } for row in rows]


__all__ = ["SQLiteV1SnapshotRepository"]
