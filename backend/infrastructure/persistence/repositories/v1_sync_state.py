"""SQLite repository for small V1 synchronization state documents."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Callable


class SQLiteV1SyncStateRepository:
    """Persistence adapter for the existing sync_state table."""

    def __init__(self, connection_factory: Callable[[], sqlite3.Connection]):
        self._connection_factory = connection_factory

    def _conn(self) -> sqlite3.Connection:
        return self._connection_factory()

    def save_sync_state(self, name: str, state: dict) -> None:
        with self._conn() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO sync_state VALUES (?,?,?)",
                (name, json.dumps(state, ensure_ascii=False),
                 datetime.now().isoformat(timespec="seconds")),
            )

    def load_sync_state(self, name: str) -> dict | None:
        row = self._conn().execute(
            "SELECT state FROM sync_state WHERE name=?", (name,)
        ).fetchone()
        if not row:
            return None
        try:
            return json.loads(row[0])
        except ValueError:
            return None


__all__ = ["SQLiteV1SyncStateRepository"]
