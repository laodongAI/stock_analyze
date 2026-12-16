# -*- coding: utf-8 -*-
"""Append-only, versioned V1 run-scoped review report persistence."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from contextlib import closing
from typing import Any, Callable, Mapping, Sequence

from infrastructure.persistence.sqlite import execute_schema_transaction


class StrategyRunReviewRepository:
    def __init__(self, connection_factory: Callable[[], sqlite3.Connection]):
        self._connection_factory = connection_factory
        self._initialize()

    def _initialize(self) -> None:
        with closing(self._connection_factory()) as db:
            db.execute("PRAGMA busy_timeout=30000")
            execute_schema_transaction(db, """
                CREATE TABLE IF NOT EXISTS strategy_run_review_report (
                    review_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    context_digest TEXT NOT NULL,
                    run_context_json TEXT NOT NULL,
                    source_fill_ids_json TEXT NOT NULL,
                    reconciliation_batch_id TEXT,
                    report_digest TEXT NOT NULL,
                    report_json TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(run_id,revision)
                );
                CREATE INDEX IF NOT EXISTS idx_strategy_run_review_latest
                  ON strategy_run_review_report(run_id,revision DESC);
                CREATE TRIGGER IF NOT EXISTS strategy_run_review_no_update
                  BEFORE UPDATE ON strategy_run_review_report
                  BEGIN SELECT RAISE(ABORT, 'strategy run review report is immutable'); END;
                CREATE TRIGGER IF NOT EXISTS strategy_run_review_no_delete
                  BEFORE DELETE ON strategy_run_review_report
                  BEGIN SELECT RAISE(ABORT, 'strategy run review report is immutable'); END;
            """)

    @staticmethod
    def _canonical(value: Any) -> str:
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False, default=str,
        )

    def create_report(
        self, *, run_context: Mapping[str, Any], report: Mapping[str, Any],
        source_fill_ids: Sequence[str], reconciliation_batch_id: str | None = None,
    ) -> dict[str, Any]:
        run = run_context.get("run") if isinstance(run_context, Mapping) else None
        run_id = str((run or {}).get("run_id") or "").strip()
        context_digest = str(run_context.get("context_digest") or "").strip()
        if not run_id or len(context_digest) != 64:
            raise ValueError("a validated V1 run context and SHA-256 digest are required")
        if not isinstance(report, Mapping):
            raise TypeError("review report must be a mapping")
        fills = sorted({str(value).strip() for value in source_fill_ids if str(value).strip()})
        context_payload = dict(run_context)
        digest_payload = dict(context_payload)
        digest_payload.pop("context_digest", None)
        actual_context_digest = hashlib.sha256(
            self._canonical(digest_payload).encode("utf-8")
        ).hexdigest()
        if actual_context_digest != context_digest:
            raise ValueError("review run context digest does not match its canonical content")
        context_json = self._canonical(context_payload)
        fills_json = self._canonical(fills)
        report_json = self._canonical(dict(report))
        report_digest = hashlib.sha256(report_json.encode("utf-8")).hexdigest()
        batch = str(reconciliation_batch_id or "").strip() or None
        with closing(self._connection_factory()) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout=30000")
            db.execute("BEGIN IMMEDIATE")
            if batch:
                table = db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' "
                    "AND name='strategy_run_external_reconciliation'"
                ).fetchone()
                if not table:
                    db.rollback()
                    raise ValueError("reconciliation batch table is not initialized")
                batch_rows = db.execute(
                    """SELECT COUNT(*) FROM strategy_run_external_reconciliation
                       WHERE run_id=? AND batch_id=?""",
                    (run_id, batch),
                ).fetchone()[0]
                if int(batch_rows) < 1:
                    db.rollback()
                    raise ValueError("review reconciliation batch must belong to the same V1 run")
            if fills:
                placeholders = ",".join("?" for _ in fills)
                rows = db.execute(
                    f"""SELECT fill_id FROM strategy_run_ledger_fill
                        WHERE run_id=? AND fill_id IN ({placeholders})""",
                    (run_id, *fills),
                ).fetchall()
                found = {str(row[0]) for row in rows}
                if found != set(fills):
                    db.rollback()
                    raise ValueError("review source fill IDs must all belong to the validated V1 run")
            existing = db.execute(
                """SELECT * FROM strategy_run_review_report
                   WHERE run_id=? AND context_digest=? AND report_digest=?
                     AND run_context_json=? AND source_fill_ids_json=?
                     AND COALESCE(reconciliation_batch_id,'')=COALESCE(?,'')
                   ORDER BY revision DESC LIMIT 1""",
                (run_id, context_digest, report_digest, context_json, fills_json, batch),
            ).fetchone()
            if existing is not None:
                db.commit()
                return self._decode(existing, replayed=True)
            revision = int(db.execute(
                "SELECT COALESCE(MAX(revision),0)+1 FROM strategy_run_review_report WHERE run_id=?",
                (run_id,),
            ).fetchone()[0])
            review_id = uuid.uuid4().hex
            db.execute(
                """INSERT INTO strategy_run_review_report
                   (review_id,run_id,revision,context_digest,run_context_json,
                    source_fill_ids_json,reconciliation_batch_id,report_digest,report_json)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                (review_id, run_id, revision, context_digest, context_json,
                 fills_json, batch, report_digest, report_json),
            )
            row = db.execute(
                "SELECT * FROM strategy_run_review_report WHERE review_id=?", (review_id,)
            ).fetchone()
            db.commit()
        return self._decode(row, replayed=False)

    @staticmethod
    def _decode(row: sqlite3.Row, replayed: bool = False) -> dict[str, Any]:
        return {
            "review_id": row["review_id"], "run_id": row["run_id"],
            "revision": int(row["revision"]), "context_digest": row["context_digest"],
            "run_context": json.loads(row["run_context_json"]),
            "source_fill_ids": json.loads(row["source_fill_ids_json"]),
            "reconciliation_batch_id": row["reconciliation_batch_id"],
            "report_digest": row["report_digest"], "report": json.loads(row["report_json"]),
            "created_at": row["created_at"], "idempotent_replay": replayed,
        }

    def list_reports(self, run_id: str) -> list[dict[str, Any]]:
        with closing(self._connection_factory()) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                "SELECT * FROM strategy_run_review_report WHERE run_id=? ORDER BY revision",
                (str(run_id),),
            ).fetchall()
        return [self._decode(row) for row in rows]


__all__ = ["StrategyRunReviewRepository"]
