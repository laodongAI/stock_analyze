"""Read-only runtime schema inventory for the legacy and Strategy V2 SQLite stores.

Run from the repository root:
    python scripts/audit_backend_persistence.py
    python scripts/audit_backend_persistence.py --no-row-counts

The script never creates, migrates, or writes to the source database files.
Only the JSON report path is written.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
from pathlib import Path
from typing import Any


def _quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def inspect_database(path: Path, include_row_counts: bool = True) -> dict[str, Any]:
    resolved = path.resolve()
    if not resolved.is_file():
        return {"path": str(resolved), "exists": False}

    uri = resolved.as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA query_only=ON")
        objects = connection.execute(
            """
            SELECT type, name, tbl_name, sql
            FROM sqlite_master
            WHERE name NOT LIKE 'sqlite_%'
            ORDER BY type, name
            """
        ).fetchall()
        tables: dict[str, Any] = {}
        for row in objects:
            if row["type"] != "table":
                continue
            table = row["name"]
            quoted = _quote_identifier(table)
            columns = [
                dict(item)
                for item in connection.execute(f"PRAGMA table_info({quoted})").fetchall()
            ]
            indexes = [
                {
                    **dict(item),
                    "columns": [
                        index_column["name"]
                        for index_column in connection.execute(
                            f"PRAGMA index_info({_quote_identifier(item['name'])})"
                        ).fetchall()
                    ],
                }
                for item in connection.execute(f"PRAGMA index_list({quoted})").fetchall()
            ]
            foreign_keys = [
                dict(item)
                for item in connection.execute(f"PRAGMA foreign_key_list({quoted})").fetchall()
            ]
            record: dict[str, Any] = {
                "columns": columns,
                "indexes": indexes,
                "foreign_keys": foreign_keys,
                "create_sql": row["sql"],
            }
            if include_row_counts:
                record["row_count"] = connection.execute(
                    f"SELECT COUNT(*) FROM {quoted}"
                ).fetchone()[0]
            tables[table] = record

        schema_objects = [
            {
                "type": row["type"],
                "name": row["name"],
                "table": row["tbl_name"],
                "sql": row["sql"],
            }
            for row in objects
        ]
        schema_payload = json.dumps(
            schema_objects, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        return {
            "path": str(resolved),
            "exists": True,
            "size_bytes": resolved.stat().st_size,
            "journal_mode": connection.execute("PRAGMA journal_mode").fetchone()[0],
            "user_version": connection.execute("PRAGMA user_version").fetchone()[0],
            "page_count": connection.execute("PRAGMA page_count").fetchone()[0],
            "freelist_count": connection.execute("PRAGMA freelist_count").fetchone()[0],
            "schema_sha256": hashlib.sha256(schema_payload).hexdigest(),
            "objects": schema_objects,
            "tables": tables,
        }
    finally:
        connection.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--strategy-v2-db",
        default=os.environ.get("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db"),
        help="Strategy V2 database path (defaults to STRATEGY_V2_DB_PATH or data_cache/strategy_v2.db)",
    )
    parser.add_argument(
        "--legacy-db",
        default="data_cache/store.db",
        help="Legacy market/operations database path",
    )
    parser.add_argument(
        "--output",
        default="data_cache/reports/backend_schema_audit.json",
        help="JSON report output path",
    )
    parser.add_argument(
        "--no-row-counts",
        action="store_true",
        help="Skip COUNT(*) for every table to reduce work on large databases",
    )
    args = parser.parse_args()

    report = {
        "generated_at_utc": __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc
        ).isoformat(),
        "read_only": True,
        "include_row_counts": not args.no_row_counts,
        "databases": {
            "legacy": inspect_database(Path(args.legacy_db), not args.no_row_counts),
            "strategy_v2": inspect_database(Path(args.strategy_v2_db), not args.no_row_counts),
        },
    }
    output = Path(args.output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    for name, database in report["databases"].items():
        if database["exists"]:
            print(
                f"{name}: {database['path']} | "
                f"{len(database['tables'])} tables | schema={database['schema_sha256']}"
            )
        else:
            print(f"{name}: database not found at {database['path']}")
    print(f"Read-only schema report written to: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
