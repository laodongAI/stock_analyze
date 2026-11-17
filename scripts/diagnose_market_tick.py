# -*- coding: utf-8 -*-
"""只读诊断 SQLite 数据库结构、表规模、索引及 WAL 空间。

默认数据库：项目根目录 data_cache/store.db
示例：
  python scripts/diagnose_market_tick.py
  python scripts/diagnose_market_tick.py --db E:/stock-analysis/data_cache/store.db
  python scripts/diagnose_market_tick.py --skip-count  # 跳过各表 COUNT(*)

只读打开数据库，不执行 checkpoint、VACUUM、DELETE、建表或任何写操作。
历史脚本只检查 market_tick；当前版本会先枚举真实表结构，不再假定行情表一定叫 market_tick。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any


def _quote_identifier(name: str) -> str:
    """安全引用从 sqlite_master 读取的标识符。"""
    return '"' + name.replace('"', '""') + '"'


def inspect_database(db_path: str | Path, count_rows: bool = True) -> dict[str, Any]:
    """只读检查数据库文件、全部业务表结构及索引。"""
    path = Path(db_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"数据库文件不存在：{path}")

    uri = f"{path.as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        schema_rows = conn.execute(
            "SELECT name, sql FROM sqlite_master "
            "WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        table_names = [row["name"] for row in schema_rows]
        tables: list[dict[str, Any]] = []

        for schema in schema_rows:
            name = schema["name"]
            quoted = _quote_identifier(name)
            columns = [
                {
                    "name": row["name"],
                    "type": row["type"],
                    "notnull": bool(row["notnull"]),
                    "primary_key": bool(row["pk"]),
                }
                for row in conn.execute(f"PRAGMA table_info({quoted})")
            ]
            indexes = [
                {
                    "name": row["name"],
                    "unique": bool(row["unique"]),
                    "origin": row["origin"],
                    "columns": [
                        item["name"]
                        for item in conn.execute(
                            f"PRAGMA index_info({_quote_identifier(row['name'])})"
                        )
                    ],
                }
                for row in conn.execute(f"PRAGMA index_list({quoted})")
            ]
            item: dict[str, Any] = {
                "name": name,
                "columns": columns,
                "indexes": indexes,
                "create_sql": schema["sql"],
            }
            if count_rows:
                item["row_count"] = conn.execute(
                    f"SELECT COUNT(*) FROM {quoted}"
                ).fetchone()[0]
            tables.append(item)

        result: dict[str, Any] = {
            "database": str(path),
            "database_bytes": path.stat().st_size,
            "wal_bytes": Path(str(path) + "-wal").stat().st_size
                if Path(str(path) + "-wal").exists() else 0,
            "shm_bytes": Path(str(path) + "-shm").stat().st_size
                if Path(str(path) + "-shm").exists() else 0,
            "page_size": conn.execute("PRAGMA page_size").fetchone()[0],
            "page_count": conn.execute("PRAGMA page_count").fetchone()[0],
            "freelist_count": conn.execute("PRAGMA freelist_count").fetchone()[0],
            "journal_mode": conn.execute("PRAGMA journal_mode").fetchone()[0],
            "table_count": len(tables),
            "tables": tables,
            "market_tick_exists": "market_tick" in table_names,
            "query_plans": inspect_query_plans(conn),
            "market_tick_health": inspect_market_tick_health(conn),
        }
        if "market_tick" not in table_names:
            result["warning"] = (
                "数据库中不存在 market_tick 表；请根据 tables 中的实际表名和字段"
                "确认行情数据的存储位置，不应据此推断行情未落库。"
            )
        if not count_rows:
            result["count_skipped"] = True
        return result
    finally:
        conn.close()


def _query_plan(conn: sqlite3.Connection, sql: str, params: tuple) -> dict[str, Any]:
    """返回 SQLite 实际 EXPLAIN QUERY PLAN；不强制指定索引。"""
    try:
        rows = conn.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()
        return {"sql": sql, "details": [str(row[3]) for row in rows]}
    except sqlite3.Error as exc:
        return {"sql": sql, "details": [], "error": str(exc)}


def inspect_query_plans(conn: sqlite3.Connection) -> dict[str, Any]:
    """检查行情常用读路径的真实查询计划，缺表时明确标记而不猜测。"""
    existing = {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    plans = {}
    cases = {
        "daily_bar_by_asset_code_order_date": (
            "daily_bar",
            "SELECT date,open,close,high,low,volume FROM daily_bar "
            "WHERE asset=? AND code=? ORDER BY date",
            ("bond", "123456"),
        ),
        "minute_bar_by_asset_code_period_order_dt": (
            "minute_bar",
            "SELECT dt,open,close,high,low,volume FROM minute_bar "
            "WHERE asset=? AND code=? AND period=? ORDER BY dt",
            ("bond", "123456", "5"),
        ),
        "market_tick_by_code_time_range_order_ts": (
            "market_tick",
            "SELECT ts,price,chg_pct,volume,amount,premium,convert_value,stock_chg "
            "FROM market_tick WHERE code=? AND ts>=? AND ts<=? ORDER BY ts LIMIT ?",
            ("123456", "2026-01-01 00:00:00", "2026-12-31 23:59:59", 10000),
        ),
        "market_tick_by_time_range_order_ts": (
            "market_tick",
            "SELECT ts,code,price FROM market_tick "
            "WHERE ts>=? AND ts<=? ORDER BY ts LIMIT ?",
            ("2026-01-01 00:00:00", "2026-12-31 23:59:59", 10000),
        ),
    }
    for name, (table, sql, params) in cases.items():
        if table not in existing:
            plans[name] = {"available": False, "reason": f"table {table} does not exist"}
            continue
        plans[name] = {"available": True, **_query_plan(conn, sql, params)}
    return plans


def inspect_market_tick_health(conn: sqlite3.Connection) -> dict[str, Any]:
    """读取 market_tick 实际最新落库时间与最近一小时写入量。"""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='market_tick'"
    ).fetchone()
    if not exists:
        return {"available": False, "reason": "market_tick table does not exist"}
    row = conn.execute(
        "SELECT MAX(ts), COUNT(*) FROM market_tick "
        "WHERE ts >= datetime('now','localtime','-1 hour')"
    ).fetchone()
    latest_ts = conn.execute("SELECT MAX(ts) FROM market_tick").fetchone()[0]
    latest_rows = 0
    latest_codes = 0
    if latest_ts:
        latest_rows, latest_codes = conn.execute(
            "SELECT COUNT(*), COUNT(DISTINCT code) FROM market_tick WHERE ts=?",
            (latest_ts,),
        ).fetchone()
    age_seconds = None
    if latest_ts:
        from datetime import datetime
        try:
            age_seconds = round(
                (datetime.now() - datetime.fromisoformat(latest_ts)).total_seconds(), 1
            )
        except ValueError:
            pass
    return {
        "available": True,
        "latest_ts": latest_ts,
        "latest_age_seconds": age_seconds,
        "latest_snapshot_rows": latest_rows,
        "latest_snapshot_codes": latest_codes,
        "last_hour_rows": row[1],
    }


def main() -> int:
    default_db = Path(__file__).resolve().parents[1] / "data_cache" / "store.db"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=str(default_db), help="SQLite store.db 路径")
    parser.add_argument("--skip-count", action="store_true", help="跳过所有表的 COUNT(*)")
    args = parser.parse_args()
    try:
        result = inspect_database(args.db, count_rows=not args.skip_count)
    except (OSError, sqlite3.Error) as exc:
        parser.error(str(exc))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
