"""Stable SQLite database target, including isolated shared in-memory databases."""
from __future__ import annotations

import sqlite3
import uuid
from os import PathLike, fspath
from typing import Any

from .connection import connect_sqlite


class SQLiteDatabaseTarget:
    """Keep a database address stable across the repository's short-lived connections.

    SQLite's plain :memory: database is connection-local. Repository adapters
    open/close a connection per operation, so accepting :memory: directly
    silently discarded the initialized schema after the constructor returned.
    This target converts it to a unique shared-cache URI and retains an anchor
    connection for the lifetime of the target. Each target remains isolated.
    """

    def __init__(self, database: str | PathLike[str]) -> None:
        address = fspath(database)
        if address == ":memory:":
            address = (
                f"file:stock_analyze_{uuid.uuid4().hex}"
                "?mode=memory&cache=shared"
            )
        self.database = address
        self.uri = address.startswith("file:")
        self.is_memory = self.uri and "mode=memory" in address
        self._anchor: sqlite3.Connection | None = None
        if self.is_memory:
            self._anchor = connect_sqlite(
                self.database,
                timeout=10,
                isolation_level=None,
                row_factory=None,
                uri=True,
            )

    def connect(self, **options: Any) -> sqlite3.Connection:
        options.setdefault("uri", self.uri)
        return connect_sqlite(self.database, **options)

    def close(self) -> None:
        """Release the anchor; callers must ensure no further connections are needed."""
        if self._anchor is not None:
            self._anchor.close()
            self._anchor = None


__all__ = ["SQLiteDatabaseTarget"]
