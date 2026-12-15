"""Infrastructure repository for historical V1 backtest-run summaries."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any, Callable


SCHEMA = """
CREATE TABLE IF NOT EXISTS backtest_run (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, kind TEXT NOT NULL,
  strategy TEXT, codes TEXT, period TEXT,
  total_ret REAL, max_dd REAL, win_rate REAL, trades INTEGER, sharpe REAL,
  detail_json TEXT
);
"""
_COLUMNS = (
    "id", "ts", "kind", "strategy", "codes", "period",
    "total_ret", "max_dd", "win_rate", "trades", "sharpe",
)


class SQLiteV1BacktestHistoryRepository:
    def __init__(self, connection_factory: Callable[[], sqlite3.Connection]) -> None:
        self._connection_factory = connection_factory

    def _ensure_schema(self, connection: sqlite3.Connection) -> None:
        connection.executescript(SCHEMA)

    def save(
        self, *, kind: str, codes: str, period: str, metrics: dict[str, Any],
        strategy: str | None = None, detail: dict[str, Any] | None = None,
        timestamp: str | None = None,
    ) -> None:
        values = metrics or {}
        with self._connection_factory() as connection:
            self._ensure_schema(connection)
            connection.execute(
                "INSERT INTO backtest_run(ts,kind,strategy,codes,period,total_ret,max_dd,win_rate,trades,sharpe,detail_json) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    timestamp or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    kind, strategy, str(codes)[:200], period,
                    float(values.get("total_return") or 0),
                    float(values.get("max_drawdown") or 0),
                    float(values.get("win_rate") or 0),
                    int(values.get("trades") or 0),
                    float(values.get("sharpe") or 0),
                    json.dumps(detail or {}, ensure_ascii=False, default=str)[:4000],
                ),
            )

    def list_recent(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connection_factory() as connection:
            self._ensure_schema(connection)
            rows = connection.execute(
                "SELECT " + ",".join(_COLUMNS) +
                " FROM backtest_run ORDER BY id DESC LIMIT ?",
                (max(1, min(int(limit), 200)),),
            ).fetchall()
        return [dict(zip(_COLUMNS, row, strict=True)) for row in rows]

    def get(self, run_id: int) -> dict[str, Any] | None:
        with self._connection_factory() as connection:
            self._ensure_schema(connection)
            row = connection.execute(
                "SELECT " + ",".join(_COLUMNS) + ",detail_json "
                "FROM backtest_run WHERE id=?",
                (int(run_id),),
            ).fetchone()
        if row is None:
            return None
        result = dict(zip(_COLUMNS, row[:len(_COLUMNS)], strict=True))
        try:
            result["report"] = json.loads(row[len(_COLUMNS)] or "{}")
        except (TypeError, ValueError):
            result["report"] = {}
            result["report_integrity"] = "invalid_json"
        return result


__all__ = ["SQLiteV1BacktestHistoryRepository"]
