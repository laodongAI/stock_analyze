"""Immutable, hash-addressed V2 review report repository."""
from __future__ import annotations


from contextlib import closing
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import uuid
from typing import Any

from backend.strategy_v2.domain.review import ReviewReport
from backend.strategy_v2.infrastructure.strategy_repository import canonical_json, content_hash
from infrastructure.persistence.sqlite import (
    SQLiteDatabaseTarget,
    connect_sqlite,
    execute_schema_transaction,
    strategy_v2_database_path,
)


class ReviewReportRepository:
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
            CREATE TABLE IF NOT EXISTS strategy_v2_review_reports(
              report_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, snapshot_id TEXT NOT NULL,
              source TEXT NOT NULL, report_json TEXT NOT NULL, report_hash TEXT NOT NULL,
              created_at TEXT NOT NULL, UNIQUE(run_id,report_hash));
            CREATE INDEX IF NOT EXISTS idx_v2_review_run
              ON strategy_v2_review_reports(run_id,created_at);
            CREATE TRIGGER IF NOT EXISTS v2_review_reports_no_update
              BEFORE UPDATE ON strategy_v2_review_reports
              BEGIN SELECT RAISE(ABORT,'V2 review reports are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS v2_review_reports_no_delete
              BEFORE DELETE ON strategy_v2_review_reports
              BEGIN SELECT RAISE(ABORT,'V2 review reports are immutable'); END;
            """)

    @staticmethod
    def _payload(report: ReviewReport) -> dict[str, Any]:
        if not isinstance(report, ReviewReport):
            raise TypeError("report must be a ReviewReport")
        return {
            "report_id": report.report_id,
            "run_id": report.run_id,
            "snapshot_id": report.snapshot_id,
            "strategy_version_refs": {
                key: dict(value) for key, value in report.strategy_version_refs.items()
            },
            "metric_definitions": [asdict(item) for item in report.metric_definitions],
            "findings": [asdict(item) for item in report.findings],
            "generated_at": report.generated_at,
            "source": report.source,
            "metadata_json": report.metadata_json,
        }

    def save_report(self, report: ReviewReport) -> dict[str, Any]:
        payload = self._payload(report)
        digest = content_hash(payload)
        created_at = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM strategy_v2_review_reports WHERE run_id=? AND report_hash=?",
                (report.run_id, digest),
            ).fetchone()
            if existing is not None:
                db.execute("COMMIT")
                return self._decode(existing)
            db.execute(
                """INSERT INTO strategy_v2_review_reports
                   (report_id,run_id,snapshot_id,source,report_json,report_hash,created_at)
                   VALUES(?,?,?,?,?,?,?)""",
                (report.report_id, report.run_id, report.snapshot_id, report.source,
                 canonical_json(payload), digest, created_at),
            )
            db.execute("COMMIT")
        return {
            **payload, "report_hash": digest, "created_at": created_at,
        }

    @staticmethod
    def _decode(row: sqlite3.Row) -> dict[str, Any]:
        payload = json.loads(row["report_json"])
        if content_hash(payload) != row["report_hash"]:
            raise ValueError("V2 复盘报告 Hash 校验失败")
        return {
            **payload, "report_hash": row["report_hash"],
            "created_at": row["created_at"],
        }

    def get_report(self, report_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT * FROM strategy_v2_review_reports WHERE report_id=?",
                (report_id,),
            ).fetchone()
        return None if row is None else self._decode(row)

    def get_latest_for_run(self, run_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as db:
            row = db.execute(
                """SELECT * FROM strategy_v2_review_reports
                   WHERE run_id=? ORDER BY created_at DESC,report_id DESC LIMIT 1""",
                (run_id,),
            ).fetchone()
        return None if row is None else self._decode(row)
