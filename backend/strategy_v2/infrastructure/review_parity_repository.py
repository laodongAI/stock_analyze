"""Immutable parity reports plus separately audited human acceptance assessments."""
from __future__ import annotations

from backend.strategy_v2.application.errors import ReviewParityError

from infrastructure.persistence.sqlite import (
    SQLiteDatabaseTarget,
    execute_schema_transaction,
    strategy_v2_database_path,
)

from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import uuid
from typing import Any, Mapping, Sequence

from backend.strategy_v2.infrastructure.strategy_repository import canonical_json, content_hash


class ReviewParityRepository:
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
            CREATE TABLE IF NOT EXISTS strategy_review_parity_reports(
              parity_report_id TEXT PRIMARY KEY, run_id TEXT, snapshot_id TEXT,
              report_json TEXT NOT NULL, report_hash TEXT NOT NULL,
              created_at TEXT NOT NULL, UNIQUE(report_hash));
            CREATE TABLE IF NOT EXISTS strategy_review_parity_assessments(
              assessment_id TEXT PRIMARY KEY, parity_report_id TEXT NOT NULL,
              reviewer TEXT NOT NULL, accepted INTEGER NOT NULL,
              explanations_json TEXT NOT NULL, assessment_hash TEXT NOT NULL,
              created_at TEXT NOT NULL,
              FOREIGN KEY(parity_report_id)
                REFERENCES strategy_review_parity_reports(parity_report_id));
            CREATE INDEX IF NOT EXISTS idx_review_parity_assessments
              ON strategy_review_parity_assessments(parity_report_id,created_at);
            CREATE TRIGGER IF NOT EXISTS review_parity_reports_no_update
              BEFORE UPDATE ON strategy_review_parity_reports
              BEGIN SELECT RAISE(ABORT,'parity reports are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS review_parity_reports_no_delete
              BEFORE DELETE ON strategy_review_parity_reports
              BEGIN SELECT RAISE(ABORT,'parity reports are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS review_parity_assessments_no_update
              BEFORE UPDATE ON strategy_review_parity_assessments
              BEGIN SELECT RAISE(ABORT,'parity assessments are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS review_parity_assessments_no_delete
              BEFORE DELETE ON strategy_review_parity_assessments
              BEGIN SELECT RAISE(ABORT,'parity assessments are immutable'); END;
            """)

    @staticmethod
    def _validate_report(report: Mapping[str, Any]) -> None:
        if report.get("same_input") is not True:
            raise ReviewParityError("parity report must prove identical input fingerprints")
        fingerprint = report.get("input_fingerprint")
        required = {
            "market_snapshot_hash", "strategy_parameters_hash",
            "trade_input_hash", "event_input_hash",
        }
        if not isinstance(fingerprint, Mapping) or any(not fingerprint.get(key) for key in required):
            raise ReviewParityError("parity report missing one or more input fingerprints")
        if set(report.get("metrics", {})) != {"losses", "missed_buys", "missed_sells"}:
            raise ReviewParityError("parity report must contain all three review metrics")
        expected_status = (
            "parity" if all(item.get("equal") is True for item in report["metrics"].values())
            else "diverged"
        )
        if report.get("status") != expected_status:
            raise ReviewParityError("parity report status does not match metric comparisons")

    def save_report(
        self, report: Mapping[str, Any], *, run_id: str | None = None,
        snapshot_id: str | None = None,
    ) -> dict[str, Any]:
        self._validate_report(report)
        payload = dict(report)
        digest = content_hash(payload)
        report_id = "parity-" + digest[:24]
        created_at = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM strategy_review_parity_reports WHERE report_hash=?",
                (digest,),
            ).fetchone()
            if existing is None:
                db.execute(
                    """INSERT INTO strategy_review_parity_reports
                       (parity_report_id,run_id,snapshot_id,report_json,report_hash,created_at)
                       VALUES(?,?,?,?,?,?)""",
                    (report_id,run_id,snapshot_id,canonical_json(payload),digest,created_at),
                )
            else:
                report_id = existing["parity_report_id"]
                created_at = existing["created_at"]
            db.execute("COMMIT")
        return {
            "parity_report_id": report_id, "run_id": run_id,
            "snapshot_id": snapshot_id, "report": payload,
            "report_hash": digest, "created_at": created_at,
            "migration_accepted": False,
        }

    def _decode(self, row: sqlite3.Row) -> dict[str, Any]:
        payload = json.loads(row["report_json"])
        if content_hash(payload) != row["report_hash"]:
            raise ReviewParityError("parity report Hash 校验失败")
        with closing(self._connect()) as db:
            assessment = db.execute(
                """SELECT * FROM strategy_review_parity_assessments
                   WHERE parity_report_id=? ORDER BY created_at DESC LIMIT 1""",
                (row["parity_report_id"],),
            ).fetchone()
        accepted = bool(assessment["accepted"]) if assessment else False
        return {
            "parity_report_id": row["parity_report_id"], "run_id": row["run_id"],
            "snapshot_id": row["snapshot_id"], "report": payload,
            "report_hash": row["report_hash"], "created_at": row["created_at"],
            "migration_accepted": accepted,
            "latest_assessment": (
                {**dict(assessment), "explanations": json.loads(assessment["explanations_json"])}
                if assessment else None
            ),
        }

    def get_report(self, parity_report_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT * FROM strategy_review_parity_reports WHERE parity_report_id=?",
                (parity_report_id,),
            ).fetchone()
        return None if row is None else self._decode(row)

    def list_reports(self, run_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            if run_id:
                rows = db.execute(
                    """SELECT * FROM strategy_review_parity_reports WHERE run_id=?
                       ORDER BY created_at DESC LIMIT ?""",
                    (run_id,max(1,min(int(limit),200))),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM strategy_review_parity_reports ORDER BY created_at DESC LIMIT ?",
                    (max(1,min(int(limit),200)),),
                ).fetchall()
        return [self._decode(row) for row in rows]

    def assess(
        self, parity_report_id: str, *, reviewer: str,
        explanations: Sequence[Mapping[str, Any]], accept: bool,
    ) -> dict[str, Any]:
        if not isinstance(reviewer, str) or not reviewer.strip():
            raise ReviewParityError("reviewer 必须填写")
        report = self.get_report(parity_report_id)
        if report is None:
            raise ReviewParityError("parity report 不存在")
        differences = []
        for metric, result in report["report"]["metrics"].items():
            for item in result.get("differences", []):
                differences.append((metric, item.get("path")))
        if any(result.get("differences_truncated") for result in report["report"]["metrics"].values()):
            raise ReviewParityError("差异明细已截断，必须先导出完整差异后才能验收")
        normalized = []
        for item in explanations:
            if not isinstance(item, Mapping):
                raise ReviewParityError("每条差异说明必须是对象")
            metric, path = item.get("metric"), item.get("path")
            text, evidence = item.get("explanation"), item.get("evidence_ref")
            if not all(isinstance(value, str) and value.strip()
                       for value in (metric,path,text,evidence)):
                raise ReviewParityError("差异说明必须包含 metric/path/explanation/evidence_ref")
            if (metric,path) not in differences:
                raise ReviewParityError(f"说明引用了不存在的差异: {metric}:{path}")
            normalized.append({
                "metric": metric, "path": path,
                "explanation": text.strip(), "evidence_ref": evidence.strip(),
            })
        keys = [(item["metric"],item["path"]) for item in normalized]
        if len(set(keys)) != len(keys):
            raise ReviewParityError("同一差异不能重复说明")
        explained = set(keys)
        unexplained = [
            {"metric": metric, "path": path}
            for metric,path in differences if (metric,path) not in explained
        ]
        if accept and unexplained:
            raise ReviewParityError(
                "存在未解释差异，不允许接受迁移"
            )
        body = {
            "parity_report_id": parity_report_id, "reviewer": reviewer.strip(),
            "accepted": bool(accept), "explanations": normalized,
            "unexplained_differences": unexplained,
        }
        digest = content_hash(body)
        assessment_id = str(uuid.uuid5(uuid.NAMESPACE_URL, digest))
        created_at = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as db:
            db.execute(
                """INSERT OR IGNORE INTO strategy_review_parity_assessments
                   (assessment_id,parity_report_id,reviewer,accepted,
                    explanations_json,assessment_hash,created_at)
                   VALUES(?,?,?,?,?,?,?)""",
                (assessment_id,parity_report_id,reviewer.strip(),int(bool(accept)),
                 canonical_json(normalized),digest,created_at),
            )
        return {
            **body, "assessment_id": assessment_id,
            "assessment_hash": digest, "created_at": created_at,
        }
