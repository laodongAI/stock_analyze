# -*- coding: utf-8 -*-
"""只读诊断 market_tick 的实际规模、SQLite/WAL 空间和查询索引。

默认数据库：项目根目录 data_cache/store.db
示例：
  python scripts/diagnose_market_tick.py
  python scripts/diagnose_market_tick.py --db E:/stock_analyze/data_cache/store.db
  python scripts/diagnose_market_tick.py --skip-count  # 跳过可能较慢的全表 COUNT
本脚本只读打开数据库，不执行 checkpoint、VACUUM、DELETE 或任何写操作。
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
from pathlib import Path
from typing import Any


def inspect_database(db_path: str | Path, count_rows: bool = True) -> dict[str, Any]:
    """只读检查数据库文件与 market_tick 表；count_rows=False 时跳过全表统计。"""
    path = Path(db_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"数据库文件不存在：{path}")

    uri = f"{path.as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        tables = {row["name"] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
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
            "market_tick_exists": "market_tick" in tables,
        }
        if "market_tick" not in tables:
            result["warning"] = "数据库中不存在 market_tick 表"
            return result

        result["columns"] = [
            row["name"] for row in conn.execute("PRAGMA table_info(market_tick)")
        ]
        result["indexes"] = [
            {"name": row["name"], "unique": bool(row["unique"])}
            for row in conn.execute("PRAGMA index_list(market_tick)")
        ]
        if count_rows:
            row = conn.execute(
                "SELECT COUNT(*) AS rows, MIN(ts) AS first_ts, MAX(ts) AS last_ts "
                "FROM market_tick"
            ).fetchone()
            result["tick_rows"] = row["rows"]
            result["first_ts"] = row["first_ts"]
            result["last_ts"] = row["last_ts"]
        else:
            result["tick_rows"] = None
            result["count_skipped"] = True

        plan = conn.execute(
            "EXPLAIN QUERY PLAN SELECT ts,price,chg_pct,volume,amount,premium,"
            "convert_value,stock_chg FROM market_tick "
            "WHERE code=? AND ts>=? AND ts<=? ORDER BY ts LIMIT ?",
            ("123456", "2026-01-01 00:00:00", "2026-12-31 23:59:59", 10000),
        ).fetchall()
        result["code_time_query_plan"] = [row["detail"] for row in plan]
        return result
    finally:
        conn.close()


def main() -> int:
    default_db = Path(__file__).resolve().parents[1] / "data_cache" / "store.db"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=str(default_db), help="SQLite store.db 路径")
    parser.add_argument("--skip-count", action="store_true", help="跳过 market_tick 全表 COUNT")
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
