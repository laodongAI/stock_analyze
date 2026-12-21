"""Durable lease/fencing queue for completed-Bar Paper decisions."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import uuid
from typing import Any, Mapping

from infrastructure.persistence.sqlite import (
    connect_sqlite, execute_schema_transaction, strategy_v2_database_path,
)
from backend.strategy_v2.infrastructure.strategy_repository import canonical_json, content_hash


class PaperWorkerConflict(RuntimeError):
    pass


class PaperWorkerRepository:
    """One durable task per account/symbol/Bar with lease fencing generations."""

    def __init__(self, database_path: str | None = None) -> None:
        self.database_path = strategy_v2_database_path(database_path)
        if self.database_path == ":memory:":
            raise ValueError("Paper worker queue requires a file-backed database")
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def _connect(self):
        return connect_sqlite(self.database_path, timeout=15, isolation_level=None,
                              busy_timeout_ms=15000, foreign_keys=True)

    @staticmethod
    def _now():
        return datetime.now(timezone.utc)

    @staticmethod
    def _stamp(value):
        return value.astimezone(timezone.utc).isoformat()

    def initialize(self):
        with closing(self._connect()) as db:
            execute_schema_transaction(db, """
            CREATE TABLE IF NOT EXISTS strategy_paper_worker_tasks(
              task_id TEXT PRIMARY KEY,
              account_id TEXT NOT NULL,
              symbol TEXT NOT NULL,
              bar_timestamp TEXT NOT NULL,
              run_id TEXT NOT NULL,
              market_snapshot_id TEXT NOT NULL,
              strategy_snapshot_id TEXT NOT NULL,
              idempotency_key TEXT NOT NULL UNIQUE,
              request_hash TEXT NOT NULL,
              payload_json TEXT NOT NULL,
              status TEXT NOT NULL CHECK(status IN
                ('queued','running','succeeded','blocked','failed')),
              lease_owner TEXT,
              lease_expires_at TEXT,
              fencing_token INTEGER NOT NULL DEFAULT 0,
              attempt_count INTEGER NOT NULL DEFAULT 0,
              result_json TEXT NOT NULL DEFAULT '{}',
              error_message TEXT,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL,
              finished_at TEXT,
              UNIQUE(account_id,symbol,bar_timestamp)
            );
            CREATE INDEX IF NOT EXISTS idx_paper_worker_claim
              ON strategy_paper_worker_tasks(status,created_at,lease_expires_at);
            CREATE TABLE IF NOT EXISTS strategy_paper_worker_events(
              event_id TEXT PRIMARY KEY,
              task_id TEXT NOT NULL REFERENCES strategy_paper_worker_tasks(task_id),
              event_type TEXT NOT NULL,
              fencing_token INTEGER NOT NULL,
              payload_json TEXT NOT NULL,
              created_at TEXT NOT NULL
            );
            CREATE TRIGGER IF NOT EXISTS paper_worker_events_no_update
              BEFORE UPDATE ON strategy_paper_worker_events
              BEGIN SELECT RAISE(ABORT,'paper worker events are append-only'); END;
            CREATE TRIGGER IF NOT EXISTS paper_worker_events_no_delete
              BEFORE DELETE ON strategy_paper_worker_events
              BEGIN SELECT RAISE(ABORT,'paper worker events are append-only'); END;
            """)

    @staticmethod
    def _event(db, task_id, event_type, token, payload):
        db.execute(
            """INSERT INTO strategy_paper_worker_events
               (event_id,task_id,event_type,fencing_token,payload_json,created_at)
               VALUES(?,?,?,?,?,?)""",
            (str(uuid.uuid4()), task_id, event_type, token,
             canonical_json(dict(payload)), PaperWorkerRepository._stamp(
                 PaperWorkerRepository._now())),
        )

    @staticmethod
    def _decode(row):
        if row is None:
            return None
        item = dict(row)
        item["payload"] = json.loads(item.pop("payload_json"))
        item["result"] = json.loads(item.pop("result_json"))
        return item

    def enqueue(self, *, account_id: str, symbol: str, bar_timestamp: str,
                run_id: str, market_snapshot_id: str, strategy_snapshot_id: str,
                payload: Mapping[str, Any]) -> dict[str, Any]:
        required = (account_id, symbol, bar_timestamp, run_id,
                    market_snapshot_id, strategy_snapshot_id)
        if any(not isinstance(x, str) or not x.strip() for x in required):
            raise ValueError("Paper task identity fields are required")
        if not isinstance(payload, Mapping):
            raise ValueError("Paper task payload must be a mapping")
        identity = {
            "account_id": account_id, "symbol": symbol,
            "bar_timestamp": bar_timestamp, "run_id": run_id,
            "market_snapshot_id": market_snapshot_id,
            "strategy_snapshot_id": strategy_snapshot_id,
        }
        key = content_hash(identity)
        request = dict(payload)
        digest = content_hash({"identity": identity, "payload": request})
        now = self._stamp(self._now())
        task_id = str(uuid.uuid4())
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM strategy_paper_worker_tasks WHERE idempotency_key=?",
                (key,),
            ).fetchone()
            if existing is not None:
                if existing["request_hash"] != digest:
                    raise PaperWorkerConflict("same account/symbol/Bar has different task inputs")
                db.execute("COMMIT")
                return self._decode(existing)
            db.execute(
                """INSERT INTO strategy_paper_worker_tasks
                   (task_id,account_id,symbol,bar_timestamp,run_id,market_snapshot_id,
                    strategy_snapshot_id,idempotency_key,request_hash,payload_json,status,
                    created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,'queued',?,?)""",
                (task_id, account_id, symbol, bar_timestamp, run_id, market_snapshot_id,
                 strategy_snapshot_id, key, digest, canonical_json(request), now, now),
            )
            self._event(db, task_id, "TASK_QUEUED", 0, identity)
            db.execute("COMMIT")
        return self.get(task_id)

    def get(self, task_id: str) -> dict[str, Any]:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT * FROM strategy_paper_worker_tasks WHERE task_id=?", (task_id,)
            ).fetchone()
        item = self._decode(row)
        if item is None:
            raise PaperWorkerConflict("Paper task not found")
        return item

    def claim_next(self, *, worker_id: str, lease_seconds: int = 30) -> dict[str, Any] | None:
        if not worker_id or not 5 <= lease_seconds <= 3600:
            raise ValueError("invalid worker_id or lease_seconds")
        now = self._now()
        now_text = self._stamp(now)
        expiry = self._stamp(now + timedelta(seconds=lease_seconds))
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT * FROM strategy_paper_worker_tasks
                   WHERE status='queued' OR
                     (status='running' AND lease_expires_at<=?)
                   ORDER BY created_at,task_id LIMIT 1""", (now_text,),
            ).fetchone()
            if row is None:
                db.execute("COMMIT")
                return None
            token = int(row["fencing_token"]) + 1
            db.execute(
                """UPDATE strategy_paper_worker_tasks SET status='running',
                   lease_owner=?,lease_expires_at=?,fencing_token=?,
                   attempt_count=attempt_count+1,updated_at=? WHERE task_id=?""",
                (worker_id, expiry, token, now_text, row["task_id"]),
            )
            self._event(db, row["task_id"], "LEASE_ACQUIRED", token,
                        {"worker_id": worker_id, "lease_expires_at": expiry})
            db.execute("COMMIT")
        return self.get(row["task_id"])

    def _assert_in_transaction(self, db, task_id, worker_id, fencing_token):
        row = db.execute(
            "SELECT status,lease_owner,lease_expires_at,fencing_token "
            "FROM strategy_paper_worker_tasks WHERE task_id=?", (task_id,),
        ).fetchone()
        if row is None or row["status"] != "running" or row["lease_owner"] != worker_id:
            raise PaperWorkerConflict("Paper worker lease owner/status changed")
        if int(row["fencing_token"]) != int(fencing_token):
            raise PaperWorkerConflict("stale Paper worker fencing token")
        if datetime.fromisoformat(row["lease_expires_at"]) <= self._now():
            raise PaperWorkerConflict("Paper worker lease expired")

    def assert_lease(self, task_id: str, *, worker_id: str, fencing_token: int):
        with closing(self._connect()) as db:
            self._assert_in_transaction(db, task_id, worker_id, fencing_token)

    def heartbeat(self, task_id: str, *, worker_id: str,
                  fencing_token: int, lease_seconds: int = 30) -> str:
        if not 5 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds out of range")
        now = self._now()
        expiry = self._stamp(now + timedelta(seconds=lease_seconds))
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            self._assert_in_transaction(db, task_id, worker_id, fencing_token)
            db.execute(
                "UPDATE strategy_paper_worker_tasks SET lease_expires_at=?,updated_at=? "
                "WHERE task_id=? AND fencing_token=?",
                (expiry, self._stamp(now), task_id, fencing_token),
            )
            self._event(db, task_id, "LEASE_HEARTBEAT", fencing_token,
                        {"worker_id": worker_id, "lease_expires_at": expiry})
            db.execute("COMMIT")
        return expiry

    def finish(self, task_id: str, *, worker_id: str, fencing_token: int,
               status: str, result: Mapping[str, Any] | None = None,
               error_message: str | None = None):
        if status not in {"succeeded", "blocked", "failed"}:
            raise ValueError("invalid terminal Paper task status")
        now = self._stamp(self._now())
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            self._assert_in_transaction(db, task_id, worker_id, fencing_token)
            db.execute(
                """UPDATE strategy_paper_worker_tasks SET status=?,result_json=?,
                   error_message=?,lease_owner=NULL,lease_expires_at=NULL,
                   updated_at=?,finished_at=? WHERE task_id=? AND fencing_token=?""",
                (status, canonical_json(dict(result or {})), error_message,
                 now, now, task_id, fencing_token),
            )
            self._event(db, task_id, "TASK_" + status.upper(), fencing_token,
                        {"worker_id": worker_id, "error_message": error_message})
            db.execute("COMMIT")

    def list_events(self, task_id: str) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM strategy_paper_worker_events WHERE task_id=? "
                "ORDER BY created_at,event_id", (task_id,),
            ).fetchall()
        return [{**dict(row), "payload": json.loads(row["payload_json"])}
                for row in rows]


__all__ = ["PaperWorkerConflict", "PaperWorkerRepository"]
