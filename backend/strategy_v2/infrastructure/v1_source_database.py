"""Read-only access to the legacy V1 SQLite source during migration audits.

The normal V1 store connection performs WAL setup, additive schema migrations
and bootstrap DDL. Migration inventory/import code must not use it: source DBs
are evidence and remain untouched until a separately approved write migration.
"""
from __future__ import annotations

from pathlib import Path
import sqlite3


def open_v1_source_readonly(database_path: str | None = None) -> sqlite3.Connection:
    """Open the configured V1 store without creating files or changing schema."""
    if database_path is None:
        from stock_analysis import store
        database_path = store.DB_PATH
    path = Path(database_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"V1 source database does not exist: {path}")
    connection = sqlite3.connect(
        path.as_uri() + "?mode=ro",
        uri=True,
        timeout=30.0,
        isolation_level=None,
    )
    connection.execute("PRAGMA query_only=ON")
    # Pin a single SQLite read snapshot so counts, rows and references cannot
    # observe different commits while the live V1 application is still running.
    connection.execute("BEGIN")
    return connection


__all__ = ["open_v1_source_readonly"]
