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
        columns = ("id", "pushed_at", "code", "name", "kind", "detail", "snapshot_id")
        sql = (
            "SELECT a.id,a.pushed_at,a.code,a.name,a.kind,a.detail,e.snapshot_id "
            "FROM recent_alert a LEFT JOIN alert_evidence e ON e.alert_id=a.id"
        )
        params: list[Any] = []
        if code:
            sql += " WHERE a.code=?"
            params.append(code)
        sql += " ORDER BY a.id DESC LIMIT ?"
        params.append(max(1, min(int(limit), 500)))
        try:
            with self._connection_factory() as connection:
                rows = connection.execute(sql, params).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower():
                raise
            if "alert_evidence" not in str(exc).lower():
                return []
            # 兼容证据表尚未初始化的旧库：保留历史记录，但明确无快照。
            try:
                with self._connection_factory() as connection:
                    rows = connection.execute(
                        "SELECT id,pushed_at,code,name,kind,detail,NULL "
                        "FROM recent_alert" + (" WHERE code=?" if code else "")
                        + " ORDER BY id DESC LIMIT ?",
                        ([code] if code else []) + [max(1, min(int(limit), 500))],
                    ).fetchall()
            except sqlite3.OperationalError as fallback_exc:
                if "no such table" in str(fallback_exc).lower():
                    return []
                raise
        result = []
        for row in rows:
            item = self._row_to_dict(columns, row)
            item["snapshot_status"] = "available" if item.get("snapshot_id") else "missing"
            result.append(item)
        return result

    def get_snapshot(self, *, alert_id: int) -> dict[str, Any] | None:
        try:
            with self._connection_factory() as connection:
                row = connection.execute(
                    "SELECT e.snapshot_id,e.schema_version,e.captured_at,e.source_as_of,"
                    "e.fingerprint,e.evidence_json,a.code,a.name,a.kind,a.detail,a.pushed_at "
                    "FROM alert_evidence e JOIN recent_alert a ON a.id=e.alert_id "
                    "WHERE e.alert_id=?",
                    (int(alert_id),),
                ).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                return None
            raise
        if row is None:
            return None
        import json
        return {
            "snapshot_id": row[0], "schema_version": row[1], "captured_at": row[2],
            "source_as_of": row[3], "fingerprint": row[4], "evidence": json.loads(row[5]),
            "alert": {"code": row[6], "name": row[7], "kind": row[8],
                      "detail": row[9], "pushed_at": row[10]},
        }


__all__ = ["SQLiteV1AlertHistoryRepository"]
