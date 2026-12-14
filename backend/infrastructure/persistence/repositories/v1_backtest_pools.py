"""SQLite repository for V1 static backtest universe pools and snapshots."""
from __future__ import annotations

import json
import re
import sqlite3
import uuid
from datetime import date, datetime
from typing import Callable


class SQLiteV1BacktestPoolRepository:
    """Persistence adapter for existing backtest universe pool tables."""

    def __init__(self, connection_factory: Callable[[], sqlite3.Connection]):
        self._connection_factory = connection_factory

    def _conn(self) -> sqlite3.Connection:
        return self._connection_factory()

    def save_backtest_universe_pool(self, name: str, codes: list[str],
                                    pool_id: str | None = None) -> dict:
        """保存静态回测标的池，并在保存日记录不可变成员快照。"""
        import re
        name = (name or "").strip()
        if not name or len(name) > 80:
            raise ValueError("标的池名称不能为空且不能超过80个字符")
        clean = []
        for raw in codes or []:
            code = str(raw).strip()
            if not re.fullmatch(r"\d{6}", code):
                raise ValueError(f"非法转债代码：{code}")
            if code not in clean:
                clean.append(code)
        if not 1 <= len(clean) <= 1000:
            raise ValueError("静态标的池需包含1~1000只转债")
        now = datetime.now().isoformat(timespec="seconds")
        pool_id = pool_id or uuid.uuid4().hex
        with self._conn() as conn:
            exists = conn.execute(
                "SELECT created_at FROM backtest_universe_pool WHERE id=?", (pool_id,)
            ).fetchone()
            created_at = exists[0] if exists else now
            try:
                conn.execute(
                    """INSERT INTO backtest_universe_pool
                       (id,name,pool_type,codes_json,filters_json,created_at,updated_at)
                       VALUES(?,?,'static',?,'{}',?,?)
                       ON CONFLICT(id) DO UPDATE SET name=excluded.name,
                         codes_json=excluded.codes_json,updated_at=excluded.updated_at""",
                    (pool_id, name, json.dumps(clean, ensure_ascii=False), created_at, now),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("标的池名称已存在，请更换名称") from exc
            conn.execute(
                """INSERT OR REPLACE INTO backtest_universe_pool_snapshot
                   (pool_id,snapshot_date,captured_at,codes_json,source)
                   VALUES(?,?,?,?,?)""",
                (pool_id, date.today().isoformat(), now,
                 json.dumps(clean, ensure_ascii=False), "pool_saved"),
            )
        return self.get_backtest_universe_pool(pool_id)
    
    def list_backtest_universe_pools(self, ) -> list[dict]:
        rows = self._conn().execute(
            "SELECT id,name,pool_type,codes_json,created_at,updated_at "
            "FROM backtest_universe_pool ORDER BY updated_at DESC,name"
        ).fetchall()
        result = []
        for pool_id, name, pool_type, codes_json, created_at, updated_at in rows:
            try:
                count = len(json.loads(codes_json))
            except (TypeError, ValueError):
                count = 0
            if pool_type == "dynamic":
                latest = self._conn().execute(
                    "SELECT codes_json FROM backtest_universe_pool_snapshot "
                    "WHERE pool_id=? ORDER BY snapshot_date DESC LIMIT 1", (pool_id,)
                ).fetchone()
                try:
                    count = len(json.loads(latest[0])) if latest else 0
                except (TypeError, ValueError):
                    count = 0
            result.append({"id": pool_id, "name": name, "pool_type": pool_type,
                           "count": count, "created_at": created_at, "updated_at": updated_at})
        return result
    
    def get_backtest_universe_pool(self, pool_id: str,
                                   as_of_date: str | None = None) -> dict | None:
        row = self._conn().execute(
            "SELECT id,name,pool_type,codes_json,filters_json,created_at,updated_at "
            "FROM backtest_universe_pool WHERE id=?", (pool_id,)
        ).fetchone()
        if not row:
            return None
        if as_of_date:
            try:
                _date = date.fromisoformat(as_of_date)
            except ValueError as exc:
                raise ValueError("历史快照日期必须使用 YYYY-MM-DD") from exc
            # 动态池必须有该日的精确收盘快照；不能把上一交易日成员沿用到缺失日期。
            # 静态池则按最后一次保存且不晚于查询日期的成员快照读取。
            date_operator = "=" if row[2] == "dynamic" else "<="
            snap = self._conn().execute(
                f"""SELECT snapshot_date,captured_at,codes_json,source,filters_json,metrics_json
                    FROM backtest_universe_pool_snapshot
                    WHERE pool_id=? AND snapshot_date {date_operator} ?
                    ORDER BY snapshot_date DESC LIMIT 1""",
                (pool_id, _date.isoformat()),
            ).fetchone()
            if not snap:
                return {"id": row[0], "name": row[1], "pool_type": row[2],
                        "codes": [], "as_of_date": _date.isoformat(),
                        "snapshot_available": False, "snapshot_date": None}
            return {"id": row[0], "name": row[1], "pool_type": row[2],
                    "codes": json.loads(snap[2]), "as_of_date": _date.isoformat(),
                    "snapshot_available": True, "snapshot_date": snap[0],
                    "captured_at": snap[1], "snapshot_source": snap[3],
                    "filters": json.loads(snap[4] or "{}"),
                    "metrics": json.loads(snap[5] or "{}")}
        return {"id": row[0], "name": row[1], "pool_type": row[2],
                "codes": json.loads(row[3]), "filters": json.loads(row[4]),
                "created_at": row[5], "updated_at": row[6],
                "snapshot_available": True}
    
    def list_backtest_universe_pool_snapshots(self, pool_id: str, start_date: str,
                                              end_date: str) -> list[dict]:
        """读取指定区间内真实落库的每日成员快照，不向前填充缺失日期。"""
        try:
            start = date.fromisoformat(start_date)
            end = date.fromisoformat(end_date)
        except (TypeError, ValueError) as exc:
            raise ValueError("快照区间必须使用 YYYY-MM-DD") from exc
        if end < start:
            raise ValueError("快照结束日期不能早于开始日期")
        rows = self._conn().execute(
            """SELECT snapshot_date,captured_at,codes_json,source,filters_json,metrics_json
               FROM backtest_universe_pool_snapshot
               WHERE pool_id=? AND snapshot_date>=? AND snapshot_date<=?
               ORDER BY snapshot_date""",
            (pool_id, start.isoformat(), end.isoformat()),
        ).fetchall()
        return [{
            "snapshot_date": row[0], "captured_at": row[1],
            "codes": json.loads(row[2]), "source": row[3],
            "filters": json.loads(row[4] or "{}"),
            "metrics": json.loads(row[5] or "{}"),
        } for row in rows]
    
    def list_bond_daily_trading_dates(self, start_date: str, end_date: str) -> list[str]:
        """从本地可转债日线沉淀中读取真实存在的交易日期。"""
        try:
            start = date.fromisoformat(start_date)
            end = date.fromisoformat(end_date)
        except (TypeError, ValueError) as exc:
            raise ValueError("交易日期区间必须使用 YYYY-MM-DD") from exc
        if end < start:
            raise ValueError("结束日期不能早于开始日期")
        return [row[0] for row in self._conn().execute(
            """SELECT DISTINCT date FROM daily_bar
               WHERE asset='bond' AND date>=? AND date<=? ORDER BY date""",
            (start.isoformat(), end.isoformat()),
        ).fetchall()]
    
    def delete_backtest_universe_pool(self, pool_id: str) -> bool:
        with self._conn() as conn:
            conn.execute("DELETE FROM backtest_universe_pool_snapshot WHERE pool_id=?", (pool_id,))
            cursor = conn.execute("DELETE FROM backtest_universe_pool WHERE id=?", (pool_id,))
        return cursor.rowcount > 0
    
    def list_backtest_universe_codes(self, status: str = "active") -> dict:
        """返回回测标的池完整代码列表，供全选/批量回测使用。"""
        status = (status or "active").strip().lower()
        if status not in ("active", "delisted", "all"):
            raise ValueError("标的状态仅支持 active、delisted、all")
        status_clause = "" if status == "all" else "WHERE status = ?"
        params = () if status == "all" else (status,)
        sql = """
          WITH bond_rows AS (
            SELECT p.code,COALESCE(NULLIF(p.name,''),u.name) AS name,p.status
              FROM bond_profile p LEFT JOIN universe u ON u.code=p.code
            UNION ALL
            SELECT u.code,u.name,'active' FROM universe u
              LEFT JOIN bond_profile p ON p.code=u.code WHERE p.code IS NULL
          )
          SELECT code,name,status FROM bond_rows
        """
        rows = self._conn().execute(
            sql + " " + status_clause + " ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END,code",
            params,
        ).fetchall()
        return {
            "status": status, "total": len(rows),
            "codes": [str(row[0]) for row in rows],
            "rows": [{"code": str(row[0]), "name": row[1], "status": row[2]} for row in rows],
        }


__all__ = ["SQLiteV1BacktestPoolRepository"]
