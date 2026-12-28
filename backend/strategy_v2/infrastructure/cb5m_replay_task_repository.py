"""Durable, fenced queue for CB5M 3/6-bar Shadow replay evaluations."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from typing import Any

from backend.infrastructure.persistence.sqlite import SQLiteDatabaseTarget, strategy_v2_database_path


def _utc(value: datetime, field: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field}_must_be_timezone_aware")
    return value.astimezone(timezone.utc)


class CB5MReplayTaskRepository:
    """SQLite task queue with idempotent enqueue and lease fencing."""

    def __init__(self, database_path: str | None = None) -> None:
        self._target = SQLiteDatabaseTarget(strategy_v2_database_path(database_path))
        if not self._target.is_memory:
            Path(self._target.database).parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def _connect(self) -> sqlite3.Connection:
        return self._target.connect(timeout=10, isolation_level=None,
                                    busy_timeout_ms=10000, foreign_keys=True)

    def initialize(self) -> None:
        with closing(self._connect()) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS cb5m_replay_task_v1(
                task_id TEXT PRIMARY KEY,
                signal_id TEXT NOT NULL,
                pool_tier TEXT NOT NULL CHECK(pool_tier IN ('LINKAGE_CORE','SPECULATIVE_GAMBLE')),
                strategy_id TEXT NOT NULL,
                strategy_version INTEGER NOT NULL CHECK(strategy_version > 0),
                symbol TEXT NOT NULL,
                scope_id TEXT NOT NULL,
                window_bars INTEGER NOT NULL CHECK(window_bars IN (3,6)),
                source_batch_id TEXT,
                trigger_exchange_ts TEXT NOT NULL,
                entry_price REAL NOT NULL CHECK(entry_price > 0),
                breakout_bar_low REAL NOT NULL CHECK(breakout_bar_low > 0),
                status TEXT NOT NULL CHECK(status IN ('PENDING','CLAIMED','COMPLETED','FAILED')),
                available_at_utc TEXT NOT NULL,
                lease_owner TEXT,
                lease_expires_at_utc TEXT,
                fencing_token INTEGER NOT NULL DEFAULT 0,
                attempt_count INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                result_event_id TEXT,
                created_at_utc TEXT NOT NULL,
                updated_at_utc TEXT NOT NULL,
                UNIQUE(signal_id,window_bars)
            )""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_cb5m_replay_ready
                ON cb5m_replay_task_v1(status,available_at_utc,lease_expires_at_utc)""")

    def enqueue(
        self, *, signal_id: str, pool_tier: str, strategy_id: str,
        strategy_version: int, symbol: str, scope_id: str,
        window_bars: int, source_batch_id: str | None,
        trigger_exchange_ts: datetime, entry_price: float,
        breakout_bar_low: float,
    ) -> bool:
        if pool_tier not in {"LINKAGE_CORE", "SPECULATIVE_GAMBLE"}:
            raise ValueError("invalid_pool_tier")
        if window_bars not in {3, 6}:
            raise ValueError("window_bars_must_be_3_or_6")
        if not all(isinstance(value, str) and value.strip() for value in (
            signal_id, strategy_id, symbol, scope_id,
        )):
            raise ValueError("replay_task_identity_required")
        if isinstance(strategy_version, bool) or not isinstance(strategy_version, int) or strategy_version < 1:
            raise ValueError("strategy_version_must_be_positive")
        if entry_price <= 0 or breakout_bar_low <= 0:
            raise ValueError("replay_task_prices_must_be_positive")
        trigger = _utc(trigger_exchange_ts, "trigger_exchange_ts").isoformat()
        now = datetime.now(timezone.utc).isoformat()
        task_id = f"{signal_id}:{window_bars}bars"
        identity = (
            signal_id, pool_tier, strategy_id, strategy_version, symbol, scope_id,
            window_bars, source_batch_id, trigger, float(entry_price), float(breakout_bar_low),
        )
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT signal_id,pool_tier,strategy_id,strategy_version,symbol,scope_id,"
                "window_bars,source_batch_id,trigger_exchange_ts,entry_price,breakout_bar_low "
                "FROM cb5m_replay_task_v1 WHERE task_id=?", (task_id,)
            ).fetchone()
            if existing:
                same = tuple(existing) == identity
                db.execute("ROLLBACK")
                if not same:
                    raise ValueError("replay_task_idempotency_conflict")
                return False
            db.execute("""INSERT INTO cb5m_replay_task_v1(
                task_id,signal_id,pool_tier,strategy_id,strategy_version,symbol,scope_id,
                window_bars,source_batch_id,trigger_exchange_ts,entry_price,breakout_bar_low,
                status,available_at_utc,created_at_utc,updated_at_utc
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'PENDING',?,?,?)""", (
                task_id, *identity, now, now, now,
            ))
            db.execute("COMMIT")
        return True

    def claim_next(
        self, *, worker_id: str, now_utc: datetime | None = None,
        lease_seconds: int = 30,
    ) -> dict[str, Any] | None:
        if not worker_id.strip() or lease_seconds < 1:
            raise ValueError("worker_id_and_positive_lease_required")
        now = _utc(now_utc or datetime.now(timezone.utc), "now_utc")
        now_text = now.isoformat()
        expires = (now + timedelta(seconds=lease_seconds)).isoformat()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT * FROM cb5m_replay_task_v1
                WHERE (status='PENDING' AND available_at_utc<=?)
                   OR (status='CLAIMED' AND lease_expires_at_utc<=?)
                ORDER BY available_at_utc,created_at_utc,task_id LIMIT 1""",
                (now_text, now_text)).fetchone()
            if row is None:
                db.execute("COMMIT")
                return None
            token = int(row["fencing_token"]) + 1
            db.execute("""UPDATE cb5m_replay_task_v1 SET status='CLAIMED',
                lease_owner=?,lease_expires_at_utc=?,fencing_token=?,
                attempt_count=attempt_count+1,updated_at_utc=?
                WHERE task_id=?""",
                (worker_id, expires, token, now_text, row["task_id"]))
            claimed = db.execute(
                "SELECT * FROM cb5m_replay_task_v1 WHERE task_id=?", (row["task_id"],)
            ).fetchone()
            db.execute("COMMIT")
        return dict(claimed)

    def complete(
        self, *, task_id: str, worker_id: str, fencing_token: int,
        result_event_id: str, now_utc: datetime | None = None,
    ) -> None:
        now = _utc(now_utc or datetime.now(timezone.utc), "now_utc").isoformat()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM cb5m_replay_task_v1 WHERE task_id=?", (task_id,)).fetchone()
            if (row is None or row["status"] != "CLAIMED" or row["lease_owner"] != worker_id
                or row["fencing_token"] != fencing_token or row["lease_expires_at_utc"] <= now):
                db.execute("ROLLBACK")
                raise ValueError("replay_task_lease_lost")
            db.execute("""UPDATE cb5m_replay_task_v1 SET status='COMPLETED',
                lease_owner=NULL,lease_expires_at_utc=NULL,result_event_id=?,
                last_error=NULL,updated_at_utc=? WHERE task_id=?""",
                (result_event_id, now, task_id))
            db.execute("COMMIT")

    def reschedule(
        self, *, task_id: str, worker_id: str, fencing_token: int,
        reason: str, retry_after_seconds: int = 30, max_attempts: int = 20,
        now_utc: datetime | None = None,
    ) -> str:
        now_dt = _utc(now_utc or datetime.now(timezone.utc), "now_utc")
        now = now_dt.isoformat()
        available = (now_dt + timedelta(seconds=max(1, retry_after_seconds))).isoformat()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM cb5m_replay_task_v1 WHERE task_id=?", (task_id,)).fetchone()
            if (row is None or row["status"] != "CLAIMED" or row["lease_owner"] != worker_id
                or row["fencing_token"] != fencing_token or row["lease_expires_at_utc"] <= now):
                db.execute("ROLLBACK")
                raise ValueError("replay_task_lease_lost")
            status = "FAILED" if row["attempt_count"] >= max_attempts else "PENDING"
            db.execute("""UPDATE cb5m_replay_task_v1 SET status=?,
                available_at_utc=?,lease_owner=NULL,lease_expires_at_utc=NULL,
                last_error=?,updated_at_utc=? WHERE task_id=?""",
                (status, available, str(reason)[:1000], now, task_id))
            db.execute("COMMIT")
        return status

    def list_tasks(self, *, status: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        if not 1 <= limit <= 5000:
            raise ValueError("limit_must_be_between_1_and_5000")
        with closing(self._connect()) as db:
            if status:
                rows = db.execute(
                    "SELECT * FROM cb5m_replay_task_v1 WHERE status=? ORDER BY created_at_utc,task_id LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM cb5m_replay_task_v1 ORDER BY created_at_utc,task_id LIMIT ?",
                    (limit,),
                ).fetchall()
        return [dict(row) for row in rows]


__all__ = ["CB5MReplayTaskRepository"]
