"""Infrastructure repository for V1 recent-alert history and immutable file snapshots."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Callable


def _snapshot_id_from_archive(value: str | None) -> str | None:
    try:
        payload = json.loads(value or "")
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    snapshot_id = str(payload.get("_alert_snapshot_id") or "")
    if len(snapshot_id) != 64 or any(char not in "0123456789abcdef" for char in snapshot_id):
        return None
    return snapshot_id


class SQLiteV1AlertHistoryRepository:
    def __init__(
        self,
        connection_factory: Callable[[], sqlite3.Connection],
        row_to_dict: Callable[[tuple[str, ...], Any], dict[str, Any]],
        snapshot_directory: str | Path,
    ) -> None:
        self._connection_factory = connection_factory
        self._row_to_dict = row_to_dict
        self._snapshot_directory = Path(snapshot_directory)

    def list_recent(self, *, code: str = "", limit: int = 100) -> list[dict[str, Any]]:
        columns = ("id", "pushed_at", "code", "name", "kind", "detail", "dedup_extra")
        sql = "SELECT id,pushed_at,code,name,kind,detail,dedup_extra FROM recent_alert"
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
        result = []
        for row in rows:
            item = self._row_to_dict(columns, row)
            snapshot_id = _snapshot_id_from_archive(item.pop("dedup_extra", None))
            available = bool(snapshot_id and (self._snapshot_directory / f"{snapshot_id}.json").is_file())
            item["snapshot_id"] = snapshot_id
            item["snapshot_status"] = "available" if available else "missing"
            result.append(item)
        return result

    def get_snapshot(self, *, alert_id: int) -> dict[str, Any] | None:
        try:
            with self._connection_factory() as connection:
                row = connection.execute(
                    "SELECT dedup_extra,code,name,kind,detail,pushed_at "
                    "FROM recent_alert WHERE id=?",
                    (int(alert_id),),
                ).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                return None
            raise
        if row is None:
            return None
        snapshot_id = _snapshot_id_from_archive(row[0])
        if snapshot_id is None:
            return None
        path = self._snapshot_directory / f"{snapshot_id}.json"
        if not path.is_file():
            return None
        evidence = json.loads(path.read_text(encoding="utf-8"))
        return {
            "snapshot_id": snapshot_id,
            "schema_version": evidence.get("schema_version"),
            "captured_at": evidence.get("captured_at"),
            "source_as_of": evidence.get("source_as_of"),
            "fingerprint": snapshot_id,
            "evidence": evidence,
            "alert": {"code": row[1], "name": row[2], "kind": row[3],
                      "detail": row[4], "pushed_at": row[5]},
        }


__all__ = ["SQLiteV1AlertHistoryRepository"]
