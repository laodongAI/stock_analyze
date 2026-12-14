"""Shared SQLite connection factory.

This module centralizes connection-level policy only. It deliberately does not
own database paths, schemas, migrations, transactions, or repository behavior.
Callers must pass their existing timeout/isolation/PRAGMA policy explicitly.
"""
from __future__ import annotations

import sqlite3
from os import PathLike
from typing import TypeAlias

SQLiteDatabase: TypeAlias = str | PathLike[str]


def connect_sqlite(
    database: SQLiteDatabase,
    *,
    timeout: float = 5.0,
    isolation_level: str | None = "",
    row_factory: type[sqlite3.Row] | None = sqlite3.Row,
    busy_timeout_ms: int | None = None,
    foreign_keys: bool = False,
    query_only: bool = False,
    uri: bool = False,
) -> sqlite3.Connection:
    """Open a SQLite connection with explicit, consistent connection options.

    The factory does not issue BEGIN/COMMIT, change journal mode, initialize
    schema, create parent directories, or silently resolve relative paths.
    Those choices remain owned by the calling repository or adapter.
    """
    if timeout < 0:
        raise ValueError("SQLite timeout must be non-negative")
    if busy_timeout_ms is not None and busy_timeout_ms < 0:
        raise ValueError("SQLite busy_timeout_ms must be non-negative")
    if query_only and not uri:
        # query_only is safe for a normal connection too; this branch is
        # intentionally not restrictive. Read-only URI mode is caller-owned.
        pass

    connection = sqlite3.connect(
        database,
        timeout=timeout,
        isolation_level=isolation_level,
        uri=uri,
    )
    if row_factory is not None:
        connection.row_factory = row_factory
    if busy_timeout_ms is not None:
        connection.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
    if foreign_keys:
        connection.execute("PRAGMA foreign_keys=ON")
    if query_only:
        connection.execute("PRAGMA query_only=ON")
    return connection
