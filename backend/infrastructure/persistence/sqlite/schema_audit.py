"""Read-only SQLite schema and row-count snapshots for migration audits."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from os import PathLike
from pathlib import Path
from typing import Any

from .connection import connect_sqlite


def _quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def backup_database_safely(
    source: str | PathLike[str],
    destination: str | PathLike[str],
    *,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Create a consistent SQLite backup through the online backup API."""
    source_path = Path(source).expanduser().resolve()
    destination_path = Path(destination).expanduser().resolve()
    if source_path == destination_path:
        raise ValueError("backup destination must differ from source database")
    if not source_path.is_file():
        raise FileNotFoundError(source_path)
    if destination_path.exists():
        raise FileExistsError(destination_path)
    temporary_path = destination_path.with_name(
        destination_path.name + ".partial"
    )
    if temporary_path.exists():
        raise FileExistsError(temporary_path)
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    source_uri = source_path.as_uri() + "?mode=ro"
    try:
        with closing(connect_sqlite(
            source_uri, uri=True, timeout=timeout, isolation_level=None,
            row_factory=None, query_only=True,
        )) as source_connection:
            with closing(connect_sqlite(
                temporary_path, timeout=timeout, isolation_level=None,
                row_factory=None,
            )) as destination_connection:
                source_connection.backup(
                    destination_connection, pages=256, sleep=0.1,
                )
                result = destination_connection.execute(
                    "PRAGMA integrity_check"
                ).fetchone()[0]
                if result != "ok":
                    raise sqlite3.DatabaseError(
                        f"SQLite backup integrity check failed: {result}"
                    )
        temporary_path.replace(destination_path)
    except BaseException:
        temporary_path.unlink(missing_ok=True)
        raise
    return {
        "source": str(source_path),
        "destination": str(destination_path),
        "integrity_check": "ok",
    }


def capture_database_snapshot(
    database: str | PathLike[str],
    *,
    include_row_counts: bool = False,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Capture schema metadata from an existing SQLite file without writing to it."""
    path = Path(database).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    uri = path.as_uri() + "?mode=ro"
    with closing(connect_sqlite(
        uri, uri=True, timeout=timeout, isolation_level=None,
        row_factory=None, query_only=True,
    )) as connection:
        objects = connection.execute(
            """SELECT type,name,tbl_name,sql FROM sqlite_master
               WHERE name NOT LIKE 'sqlite_%'
               ORDER BY type,name"""
        ).fetchall()
        schema = []
        row_counts = {}
        for object_type, name, table_name, sql in objects:
            item = {
                "type": object_type, "name": name,
                "table_name": table_name, "sql": sql,
            }
            if object_type == "table":
                quoted = _quote_identifier(name)
                item["columns"] = [
                    {
                        "cid": row[0], "name": row[1], "type": row[2],
                        "notnull": row[3], "default": row[4], "pk": row[5],
                    }
                    for row in connection.execute(
                        f"PRAGMA table_info({quoted})"
                    ).fetchall()
                ]
                item["indexes"] = []
                for index in connection.execute(
                    f"PRAGMA index_list({quoted})"
                ).fetchall():
                    index_name = index[1]
                    index_info = connection.execute(
                        f"PRAGMA index_info({_quote_identifier(index_name)})"
                    ).fetchall()
                    item["indexes"].append({
                        "name": index_name, "unique": index[2],
                        "origin": index[3] if len(index) > 3 else None,
                        "columns": [entry[2] for entry in index_info],
                    })
                item["foreign_keys"] = [
                    {
                        "id": row[0], "seq": row[1], "table": row[2],
                        "from": row[3], "to": row[4],
                        "on_update": row[5], "on_delete": row[6],
                    }
                    for row in connection.execute(
                        f"PRAGMA foreign_key_list({quoted})"
                    ).fetchall()
                ]
                item["indexes"].sort(key=lambda index: index["name"])
                if include_row_counts:
                    row_counts[name] = int(connection.execute(
                        f"SELECT COUNT(*) FROM {quoted}"
                    ).fetchone()[0])
            schema.append(item)
        canonical = json.dumps(
            schema, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        )
        return {
            "database": str(path),
            "schema_fingerprint": hashlib.sha256(
                canonical.encode("utf-8")
            ).hexdigest(),
            "schema": schema,
            "row_counts": row_counts if include_row_counts else None,
            "page_count": connection.execute("PRAGMA page_count").fetchone()[0],
            "freelist_count": connection.execute("PRAGMA freelist_count").fetchone()[0],
            "journal_mode": connection.execute("PRAGMA journal_mode").fetchone()[0],
            "user_version": connection.execute("PRAGMA user_version").fetchone()[0],
        }


def compare_database_snapshots(left: dict, right: dict) -> dict[str, Any]:
    """Compare schema objects and optional row counts without mutating either file."""
    left_objects = {
        (item["type"], item["name"]): item for item in left.get("schema", [])
    }
    right_objects = {
        (item["type"], item["name"]): item for item in right.get("schema", [])
    }
    left_keys, right_keys = set(left_objects), set(right_objects)
    changed = [
        {"type": key[0], "name": key[1]}
        for key in sorted(left_keys & right_keys)
        if left_objects[key] != right_objects[key]
    ]
    left_counts = left.get("row_counts")
    right_counts = right.get("row_counts")
    count_deltas = None
    if left_counts is not None and right_counts is not None:
        names = set(left_counts) | set(right_counts)
        count_deltas = {
            name: {
                "left": left_counts.get(name, 0),
                "right": right_counts.get(name, 0),
                "delta": right_counts.get(name, 0) - left_counts.get(name, 0),
            }
            for name in sorted(names)
            if left_counts.get(name, 0) != right_counts.get(name, 0)
        }
    return {
        "same_schema": left.get("schema_fingerprint") == right.get("schema_fingerprint"),
        "added": [
            {"type": key[0], "name": key[1]} for key in sorted(right_keys - left_keys)
        ],
        "removed": [
            {"type": key[0], "name": key[1]} for key in sorted(left_keys - right_keys)
        ],
        "changed": changed,
        "row_count_deltas": count_deltas,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only SQLite schema and optional row-count audit.",
    )
    parser.add_argument("databases", nargs="+", help="Existing SQLite files or safe copies")
    parser.add_argument(
        "--row-counts", action="store_true",
        help="Count every table (may be expensive on large databases)",
    )
    parser.add_argument("--backup-to", help="Create a consistent safe copy before auditing one database")
    parser.add_argument("--output", help="Optional JSON report path")
    args = parser.parse_args(argv)
    if len(args.databases) > 2:
        parser.error("provide one database or a pair to compare")
    backup = None
    audit_paths = list(args.databases)
    if args.backup_to:
        if len(audit_paths) != 1:
            parser.error("--backup-to requires exactly one source database")
        backup = backup_database_safely(audit_paths[0], args.backup_to)
        audit_paths = [backup["destination"]]
    snapshots = [
        capture_database_snapshot(path, include_row_counts=args.row_counts)
        for path in audit_paths
    ]
    report: dict[str, Any] = {"backup": backup, "snapshots": snapshots}
    if len(snapshots) == 2:
        report["comparison"] = compare_database_snapshots(
            snapshots[0], snapshots[1],
        )
    rendered = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    if args.output:
        output_path = Path(args.output).expanduser().resolve()
        database_paths = {
            Path(value).expanduser().resolve()
            for value in [*args.databases, *audit_paths]
        }
        if output_path in database_paths:
            parser.error("report output path must not overwrite an audited database")
        output_path.write_text(rendered + "\n", encoding="utf-8")
    else:
        sys.stdout.write(rendered + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "backup_database_safely", "capture_database_snapshot",
    "compare_database_snapshots", "main",
]
