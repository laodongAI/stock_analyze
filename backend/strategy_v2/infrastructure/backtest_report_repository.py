"""Immutable, hash-addressed backtest evidence repository."""
from __future__ import annotations


from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import uuid
from typing import Any, Mapping

from backend.strategy_v2.infrastructure.strategy_repository import canonical_json, content_hash
from infrastructure.persistence.sqlite import (
    SQLiteDatabaseTarget,
    connect_sqlite,
    execute_schema_transaction,
    strategy_v2_database_path,
)


class BacktestReportRepository:
    def __init__(self, database_path: str | None = None) -> None:
        self._database_target = SQLiteDatabaseTarget(
            strategy_v2_database_path(database_path)
        )
        self.database_path = self._database_target.database
        if not self._database_target.is_memory:
            Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def _connect(self) -> sqlite3.Connection:
        return self._database_target.connect(
            timeout=10,
            isolation_level=None,
            busy_timeout_ms=10000,
            foreign_keys=True,
        )

    def initialize(self) -> None:
        with closing(self._connect()) as db:
            execute_schema_transaction(db, """
            CREATE TABLE IF NOT EXISTS strategy_backtest_reports(
              report_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, snapshot_id TEXT NOT NULL,
              suite_hash TEXT NOT NULL, status TEXT NOT NULL, out_of_sample INTEGER NOT NULL,
              sample_count INTEGER NOT NULL, metrics_json TEXT NOT NULL,
              report_json TEXT NOT NULL, report_hash TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TRIGGER IF NOT EXISTS backtest_reports_no_update BEFORE UPDATE ON strategy_backtest_reports
              BEGIN SELECT RAISE(ABORT,'backtest reports are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS backtest_reports_no_delete BEFORE DELETE ON strategy_backtest_reports
              BEGIN SELECT RAISE(ABORT,'backtest reports are immutable'); END;
            """)

    def save_report(self, report: Mapping[str, Any]) -> dict[str, Any]:
        required = ("run_id", "snapshot_id", "suite_hash", "status", "out_of_sample",
                    "sample_count", "metrics")
        if any(key not in report for key in required):
            raise ValueError("回测报告缺少必需字段")
        payload = dict(report)
        digest, report_id = content_hash(payload), str(uuid.uuid4())
        created_at = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""INSERT INTO strategy_backtest_reports
                (report_id,run_id,snapshot_id,suite_hash,status,out_of_sample,sample_count,
                 metrics_json,report_json,report_hash,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (report_id, payload["run_id"], payload["snapshot_id"], payload["suite_hash"],
                 payload["status"], int(bool(payload["out_of_sample"])), int(payload["sample_count"]),
                 canonical_json(payload["metrics"]), canonical_json(payload), digest, created_at))
            db.execute("COMMIT")
        return {"report_id": report_id, "report_hash": digest, **payload, "created_at": created_at}

    def get_report(self, report_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM strategy_backtest_reports WHERE report_id=?",
                             (report_id,)).fetchone()
        if row is None:
            return None
        payload = json.loads(row["report_json"])
        if content_hash(payload) != row["report_hash"]:
            raise ValueError("回测报告哈希校验失败")
        return {"report_id": row["report_id"], "report_hash": row["report_hash"],
                **payload, "created_at": row["created_at"]}

    def list_reports(self, snapshot_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            rows = db.execute("""SELECT report_id,run_id,status,out_of_sample,sample_count,
                report_hash,created_at FROM strategy_backtest_reports
                WHERE snapshot_id=? ORDER BY created_at DESC LIMIT ?""",
                (snapshot_id, max(1, min(limit, 200)))).fetchall()
        return [dict(row) for row in rows]
