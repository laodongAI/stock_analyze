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
