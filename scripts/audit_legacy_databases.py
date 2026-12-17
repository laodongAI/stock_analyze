#!/usr/bin/env python3
"""Read-only inventory for legacy SQLite databases.

This command never creates tables or modifies the source databases. It records
schema objects, columns, indexes, foreign keys, row counts and integrity checks
so a later migration can be mapped and reconciled explicitly.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def inspect_database(path: Path) -> dict[str, Any]:
    path = path.expanduser().resolve()
    if not path.is_file():
        return {"path": str(path), "status": "missing", "error": "database file does not exist"}

    uri = path.as_uri() + "?mode=ro"
    try:
        connection = sqlite3.connect(uri, uri=True, timeout=30)
        connection.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        return {"path": str(path), "status": "error", "error": f"{type(exc).__name__}: {exc}"}

    try:
        connection.execute("PRAGMA query_only = ON")
        integrity_rows = connection.execute("PRAGMA integrity_check").fetchall()
        integrity = [str(row[0]) for row in integrity_rows]
        foreign_key_rows = connection.execute("PRAGMA foreign_key_check").fetchall()

        objects = connection.execute(
            """SELECT type, name, tbl_name, sql
               FROM sqlite_master
               WHERE name NOT LIKE 'sqlite_%'
               ORDER BY type, name"""
        ).fetchall()

        tables: list[dict[str, Any]] = []
        for item in objects:
            if item["type"] != "table":
                continue
            table = str(item["name"])
            quoted = quote_identifier(table)
            columns = [
                dict(row) for row in connection.execute(f"PRAGMA table_info({quoted})")
            ]
            foreign_keys = [
                dict(row) for row in connection.execute(f"PRAGMA foreign_key_list({quoted})")
            ]
            indexes = []
            for index_row in connection.execute(f"PRAGMA index_list({quoted})"):
                index = dict(index_row)
                index_name = str(index["name"])
                index["columns"] = [
                    dict(row) for row in connection.execute(
                        f"PRAGMA index_info({quote_identifier(index_name)})"
                    )
                ]
                indexes.append(index)
            try:
                count = int(connection.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0])
                count_error = None
            except sqlite3.Error as exc:
                count, count_error = None, f"{type(exc).__name__}: {exc}"
            tables.append({
                "name": table,
                "sql": item["sql"],
                "row_count": count,
                "row_count_error": count_error,
                "columns": columns,
                "indexes": indexes,
                "foreign_keys": foreign_keys,
            })

        schema_payload = [
            {
                "type": str(row["type"]),
                "name": str(row["name"]),
                "table": str(row["tbl_name"]),
                "sql": row["sql"],
            }
            for row in objects
        ]
        schema_hash = hashlib.sha256(
            json.dumps(
                schema_payload, ensure_ascii=False, sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()

        return {
            "path": str(path),
            "status": "ok",
            "file_size_bytes": path.stat().st_size,
            "last_modified_utc": datetime.fromtimestamp(
                path.stat().st_mtime, timezone.utc
            ).isoformat(),
            "sqlite_version": sqlite3.sqlite_version,
            "user_version": int(connection.execute("PRAGMA user_version").fetchone()[0]),
            "journal_mode": str(connection.execute("PRAGMA journal_mode").fetchone()[0]),
            "integrity_check": integrity,
            "foreign_key_violation_count": len(foreign_key_rows),
            "foreign_key_violations": [list(row) for row in foreign_key_rows[:200]],
            "schema_sha256": schema_hash,
            "objects": [
                {"type": str(row["type"]), "name": str(row["name"]),
                 "table": str(row["tbl_name"]), "sql": row["sql"]}
                for row in objects
            ],
            "tables": tables,
            "views": [str(row["name"]) for row in objects if row["type"] == "view"],
            "triggers": [str(row["name"]) for row in objects if row["type"] == "trigger"],
        }
    except sqlite3.Error as exc:
        return {"path": str(path), "status": "error", "error": f"{type(exc).__name__}: {exc}"}
    finally:
        connection.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store-db", type=Path, help="Path to the legacy V1 store.db")
    parser.add_argument("--strategy-db", type=Path, help="Path to strategy_v2.db")
    parser.add_argument("--output", type=Path, help="Write the JSON report to this path")
    parser.add_argument(
        "--strict", action="store_true",
        help="Exit non-zero if a database is missing, unreadable, corrupt or has FK violations",
    )
    args = parser.parse_args()
    if not args.store_db and not args.strategy_db:
        parser.error("provide at least one of --store-db or --strategy-db")

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "read_only": True,
        "databases": {},
    }
    for name, path in (("v1_store", args.store_db), ("strategy_v2", args.strategy_db)):
        if path is not None:
            report["databases"][name] = inspect_database(path)

    rendered = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    print(rendered)
    if args.output:
        output = args.output.expanduser().resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(rendered + "\n", encoding="utf-8")

    if args.strict:
        for result in report["databases"].values():
            if result.get("status") != "ok":
                return 2
            if result.get("integrity_check") != ["ok"]:
                return 2
            if result.get("foreign_key_violation_count", 0):
                return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
