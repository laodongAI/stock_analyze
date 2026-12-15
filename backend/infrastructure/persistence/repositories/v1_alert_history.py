"""Infrastructure repository for the V1 recent-alert history table."""
from __future__ import annotations

import sqlite3
from typing import Any, Callable


class SQLiteV1AlertHistoryRepository:
    def __init__(
        self, connection_factory: Callable[[], sqlite3.Connection],
        row_to_dict: Callable[[tuple[str, ...], Any], dict[str, Any]],
    ) -> None:
        self._connection_factory = connection_factory
        self._row_to_dict = row_to_dict

    def list_recent(self, *, code: str = "", limit: int = 100) -> list[dict[str, Any]]:
        columns = ("pushed_at", "code", "name", "kind", "detail")
        sql = f"SELECT {', '.join(columns)} FROM recent_alert"
        params: list[Any] = []
        if code:
            sql += " WHERE code=?"
            params.append(code)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, min(int(limit), 500)))
        try:
            with self._connection_factory() as connection:
                rows = connection.execute(sql, params).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                return []
            raise
        return [self._row_to_dict(columns, row) for row in rows]


__all__ = ["SQLiteV1AlertHistoryRepository"]
