"""Durable SQLite queue for strategy backtest jobs.

Jobs are independent from execution workers: submitting a job commits its
request before any worker starts. Claims are serialized with BEGIN IMMEDIATE
and protected by expiring leases so a crashed worker cannot hold a job forever.
"""
from __future__ import annotations

from infrastructure.persistence.sqlite import connect_sqlite

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import uuid
from typing import Any, Mapping

from backend.strategy_v2.infrastructure.strategy_repository import canonical_json, content_hash
from infrastructure.persistence.sqlite import execute_schema_transaction


class BacktestJobError(RuntimeError):
    pass


class BacktestJobConflict(BacktestJobError):
    pass


class BacktestJobRepository:
    """Persistent, lease-based queue with append-only job events."""

    TERMINAL = {"succeeded", "failed", "blocked"}

    def __init__(self, database_path: str | None = None) -> None:
        self.database_path = database_path or os.getenv(
            "STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db"
        )
        if self.database_path == ":memory:":
            raise ValueError("持久化回测队列必须使用文件型 SQLite，不能使用 :memory:")
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def _connect(self) -> sqlite3.Connection:
        return connect_sqlite(
            self.database_path,
            timeout=15,
            isolation_level=None,
            busy_timeout_ms=15000,
            foreign_keys=True,
        )

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def _stamp(value: datetime) -> str:
        return value.astimezone(timezone.utc).isoformat()

    @staticmethod
    def _event(db: sqlite3.Connection, job_id: str, event_type: str,
               payload: Mapping[str, Any]) -> None:
        db.execute(
            """INSERT INTO strategy_backtest_job_events
               (event_id,job_id,event_type,payload_json,created_at)
               VALUES(?,?,?,?,?)""",
            (str(uuid.uuid4()), job_id, event_type, canonical_json(dict(payload)),
             BacktestJobRepository._stamp(BacktestJobRepository._now())),
        )

    def initialize(self) -> None:
        with closing(self._connect()) as db:
            execute_schema_transaction(db, """
            CREATE TABLE IF NOT EXISTS strategy_backtest_jobs(
              job_id TEXT PRIMARY KEY,
              run_id TEXT NOT NULL UNIQUE,
              idempotency_key TEXT NOT NULL UNIQUE,
              request_hash TEXT NOT NULL,
              payload_json TEXT NOT NULL,
              status TEXT NOT NULL CHECK(status IN
                ('queued','running','succeeded','failed','blocked')),
              lease_owner TEXT,
              lease_expires_at TEXT,
              attempt_count INTEGER NOT NULL DEFAULT 0,
              max_attempts INTEGER NOT NULL DEFAULT 3,
              result_json TEXT NOT NULL DEFAULT '{}',
              error_code TEXT,
              error_message TEXT,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL,
              started_at TEXT,
              finished_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_backtest_jobs_claim
              ON strategy_backtest_jobs(status,created_at,lease_expires_at);
            CREATE TABLE IF NOT EXISTS strategy_backtest_job_events(
              event_id TEXT PRIMARY KEY,
              job_id TEXT NOT NULL,
              event_type TEXT NOT NULL,
              payload_json TEXT NOT NULL,
              created_at TEXT NOT NULL,
              FOREIGN KEY(job_id) REFERENCES strategy_backtest_jobs(job_id)
            );
            CREATE INDEX IF NOT EXISTS idx_backtest_job_events
              ON strategy_backtest_job_events(job_id,created_at,event_id);
            CREATE TRIGGER IF NOT EXISTS backtest_job_events_no_update
              BEFORE UPDATE ON strategy_backtest_job_events
              BEGIN SELECT RAISE(ABORT,'backtest job events are append-only'); END;
            CREATE TRIGGER IF NOT EXISTS backtest_job_events_no_delete
              BEFORE DELETE ON strategy_backtest_job_events
              BEGIN SELECT RAISE(ABORT,'backtest job events are append-only'); END;
            """)

    @staticmethod
    def _decode(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        item = dict(row)
        item["payload"] = json.loads(item.pop("payload_json"))
        item["result"] = json.loads(item.pop("result_json"))
        return item

    def create_job(
        self, *, payload: Mapping[str, Any], idempotency_key: str,
        job_id: str | None = None, run_id: str | None = None,
        max_attempts: int = 3,
    ) -> dict[str, Any]:
        if not isinstance(payload, Mapping) or not payload:
            raise ValueError("回测任务 payload 不能为空")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("idempotency_key 必填")
        if not isinstance(max_attempts, int) or isinstance(max_attempts, bool) or not 1 <= max_attempts <= 10:
            raise ValueError("max_attempts 必须在 1 到 10 之间")
        job_id = job_id or str(uuid.uuid4())
        run_id = run_id or job_id
        request = dict(payload)
        digest = content_hash(request)
        now = self._stamp(self._now())
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM strategy_backtest_jobs WHERE idempotency_key=?",
                (idempotency_key.strip(),),
            ).fetchone()
            if existing is not None:
                if existing["request_hash"] != digest:
                    raise BacktestJobConflict("idempotency_key 已用于不同的回测请求")
                db.execute("COMMIT")
                return self._decode(existing)  # type: ignore[return-value]
            if db.execute(
                "SELECT 1 FROM strategy_backtest_jobs WHERE run_id=? OR job_id=?",
                (run_id, job_id),
            ).fetchone():
                raise BacktestJobConflict("job_id 或 run_id 已存在")
            db.execute(
                """INSERT INTO strategy_backtest_jobs
                   (job_id,run_id,idempotency_key,request_hash,payload_json,status,
                    max_attempts,created_at,updated_at)
                   VALUES(?,?,?,?,?,'queued',?,?,?)""",
                (job_id, run_id, idempotency_key.strip(), digest,
                 canonical_json(request), max_attempts, now, now),
            )
            self._event(db, job_id, "JOB_QUEUED", {
                "run_id": run_id, "request_hash": digest,
                "max_attempts": max_attempts,
            })
            db.execute("COMMIT")
        return self.get_job(job_id)

    def claim_next(self, *, worker_id: str, lease_seconds: int = 120) -> dict[str, Any] | None:
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id 必填")
        if not isinstance(lease_seconds, int) or isinstance(lease_seconds, bool) or not 5 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds 必须在 5 到 3600 秒之间")
        now_dt = self._now()
        now = self._stamp(now_dt)
        expires = self._stamp(now_dt + timedelta(seconds=lease_seconds))
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            while True:
                row = db.execute(
                    """SELECT * FROM strategy_backtest_jobs
                       WHERE status='queued'
                          OR (status='running' AND lease_expires_at IS NOT NULL
                              AND lease_expires_at<=?)
                       ORDER BY created_at,job_id LIMIT 1""",
                    (now,),
                ).fetchone()
                if row is None:
                    db.execute("COMMIT")
                    return None
                if int(row["attempt_count"]) >= int(row["max_attempts"]):
                    db.execute(
                        """UPDATE strategy_backtest_jobs
                           SET status='failed',lease_owner=NULL,lease_expires_at=NULL,
                               error_code='WORKER_LEASE_EXHAUSTED',
                               error_message='任务租约过期且已达到最大尝试次数',
                               updated_at=?,finished_at=? WHERE job_id=?""",
                        (now, now, row["job_id"]),
                    )
                    self._event(db, row["job_id"], "JOB_FAILED", {
                        "reason": "lease_exhausted",
                        "attempt_count": row["attempt_count"],
                    })
                    continue
                previous_owner = row["lease_owner"]
                attempt = int(row["attempt_count"]) + 1
                db.execute(
                    """UPDATE strategy_backtest_jobs
                       SET status='running',lease_owner=?,lease_expires_at=?,
                           attempt_count=?,updated_at=?,started_at=COALESCE(started_at,?)
                       WHERE job_id=?""",
                    (worker_id.strip(), expires, attempt, now, now, row["job_id"]),
                )
                self._event(db, row["job_id"], "JOB_CLAIMED", {
                    "worker_id": worker_id.strip(), "attempt": attempt,
                    "lease_expires_at": expires, "reclaimed_from": previous_owner,
                })
                claimed = db.execute(
                    "SELECT * FROM strategy_backtest_jobs WHERE job_id=?",
                    (row["job_id"],),
                ).fetchone()
                db.execute("COMMIT")
                return self._decode(claimed)

    def assert_lease(self, job_id: str, *, worker_id: str) -> None:
        """Read-only fencing check for long-running execution checkpoints."""
        now = self._stamp(self._now())
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT status,lease_owner,lease_expires_at FROM strategy_backtest_jobs WHERE job_id=?",
                (job_id,),
            ).fetchone()
        if row is None:
            raise BacktestJobError(f"回测任务不存在: {job_id}")
        if (row["status"] != "running" or row["lease_owner"] != worker_id
                or row["lease_expires_at"] is None or row["lease_expires_at"] <= now):
            raise BacktestJobConflict("任务租约已失效，当前 Worker 必须停止执行")

    def heartbeat(self, job_id: str, *, worker_id: str,
                  lease_seconds: int = 120) -> dict[str, Any]:
        if not isinstance(lease_seconds, int) or isinstance(lease_seconds, bool) or not 5 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds 必须在 5 到 3600 秒之间")
        now_dt = self._now()
        now = self._stamp(now_dt)
        expires = self._stamp(now_dt + timedelta(seconds=lease_seconds))
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM strategy_backtest_jobs WHERE job_id=?", (job_id,)
            ).fetchone()
            if row is None:
                raise BacktestJobError(f"回测任务不存在: {job_id}")
            if row["status"] != "running" or row["lease_owner"] != worker_id:
                raise BacktestJobConflict("任务租约不属于当前 Worker")
            if row["lease_expires_at"] is None or row["lease_expires_at"] <= now:
                raise BacktestJobConflict("任务租约已过期，Worker 不得继续执行")
            db.execute(
                "UPDATE strategy_backtest_jobs SET lease_expires_at=?,updated_at=? WHERE job_id=?",
                (expires, now, job_id),
            )
            self._event(db, job_id, "JOB_HEARTBEAT", {
                "worker_id": worker_id, "lease_expires_at": expires,
            })
            db.execute("COMMIT")
        return self.get_job(job_id)

    def finish(
        self, job_id: str, *, worker_id: str, status: str,
        result: Mapping[str, Any] | None = None,
        error_code: str | None = None, error_message: str | None = None,
    ) -> dict[str, Any]:
        if status not in self.TERMINAL:
            raise ValueError("任务结束状态必须是 succeeded、failed 或 blocked")
        now = self._stamp(self._now())
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM strategy_backtest_jobs WHERE job_id=?", (job_id,)
            ).fetchone()
            if row is None:
                raise BacktestJobError(f"回测任务不存在: {job_id}")
            if row["status"] != "running" or row["lease_owner"] != worker_id:
                raise BacktestJobConflict("任务租约不属于当前 Worker")
            if row["lease_expires_at"] is None or row["lease_expires_at"] <= now:
                raise BacktestJobConflict("任务租约已过期，拒绝过期 Worker 写入结果")
            db.execute(
                """UPDATE strategy_backtest_jobs SET status=?,result_json=?,
                   error_code=?,error_message=?,lease_owner=NULL,lease_expires_at=NULL,
                   updated_at=?,finished_at=? WHERE job_id=?""",
                (status, canonical_json(dict(result or {})), error_code,
                 error_message[:1000] if error_message else None, now, now, job_id),
            )
            self._event(db, job_id, f"JOB_{status.upper()}", {
                "worker_id": worker_id, "result": dict(result or {}),
                "error_code": error_code, "error_message": error_message,
            })
            db.execute("COMMIT")
        return self.get_job(job_id)

    def fail_or_retry(
        self, job_id: str, *, worker_id: str, error_code: str,
        error_message: str, retryable: bool = True,
    ) -> dict[str, Any]:
        now = self._stamp(self._now())
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM strategy_backtest_jobs WHERE job_id=?", (job_id,)
            ).fetchone()
            if row is None:
                raise BacktestJobError(f"回测任务不存在: {job_id}")
            if row["status"] != "running" or row["lease_owner"] != worker_id:
                raise BacktestJobConflict("任务租约不属于当前 Worker")
            if row["lease_expires_at"] is None or row["lease_expires_at"] <= now:
                raise BacktestJobConflict("任务租约已过期，拒绝过期 Worker 更新任务")
            retry = retryable and int(row["attempt_count"]) < int(row["max_attempts"])
            status = "queued" if retry else "failed"
            finished = None if retry else now
            db.execute(
                """UPDATE strategy_backtest_jobs SET status=?,lease_owner=NULL,
                   lease_expires_at=NULL,error_code=?,error_message=?,updated_at=?,
                   finished_at=? WHERE job_id=?""",
                (status, error_code, error_message[:1000], now, finished, job_id),
            )
            self._event(db, job_id, "JOB_RETRY_SCHEDULED" if retry else "JOB_FAILED", {
                "worker_id": worker_id, "attempt": row["attempt_count"],
                "retryable": retryable, "error_code": error_code,
                "error_message": error_message[:1000],
            })
            db.execute("COMMIT")
        return self.get_job(job_id)

    def get_job(self, job_id: str) -> dict[str, Any]:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT * FROM strategy_backtest_jobs WHERE job_id=?", (job_id,)
            ).fetchone()
        if row is None:
            raise BacktestJobError(f"回测任务不存在: {job_id}")
        return self._decode(row)  # type: ignore[return-value]

    def get_by_idempotency_key(self, key: str) -> dict[str, Any]:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT * FROM strategy_backtest_jobs WHERE idempotency_key=?", (key,)
            ).fetchone()
        if row is None:
            raise BacktestJobError(f"回测任务不存在: {key}")
        return self._decode(row)  # type: ignore[return-value]

    def list_events(self, job_id: str) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            rows = db.execute(
                """SELECT event_id,job_id,event_type,payload_json,created_at
                   FROM strategy_backtest_job_events WHERE job_id=?
                   ORDER BY created_at,event_id""", (job_id,)
            ).fetchall()
        return [{**dict(row), "payload": json.loads(row["payload_json"])}
                for row in rows]
