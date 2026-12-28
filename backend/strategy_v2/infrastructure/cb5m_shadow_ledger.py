"""Append-only CB5M shadow evidence ledger; no trading/account side effects."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any, Mapping

from backend.infrastructure.persistence.sqlite import SQLiteDatabaseTarget, strategy_v2_database_path


class CB5MShadowLedger:
    """Append immutable signal, synthetic execution, evaluation and rollback events."""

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
            db.execute("""CREATE TABLE IF NOT EXISTS cb5m_shadow_event_v1(
                event_id TEXT PRIMARY KEY,
                event_type TEXT NOT NULL CHECK(event_type IN
                    ('SIGNAL','SYNTHETIC_EXECUTION','EVALUATION','STRATEGY_ROLLBACK')),
                signal_id TEXT NOT NULL,
                pool_tier TEXT NOT NULL,
                strategy_version TEXT NOT NULL,
                source_batch_id TEXT,
                exchange_ts TEXT,
                created_at_utc TEXT NOT NULL,
                execution_authorized_snapshot INTEGER NOT NULL DEFAULT 0
                    CHECK(execution_authorized_snapshot=0),
                payload_json TEXT NOT NULL
            )""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_cb5m_shadow_pool_ts
                ON cb5m_shadow_event_v1(pool_tier,event_type,exchange_ts)""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_cb5m_shadow_batch
                ON cb5m_shadow_event_v1(source_batch_id,event_type)""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_cb5m_shadow_signal
                ON cb5m_shadow_event_v1(signal_id,event_type)""")

    def append_event(
        self, *, event_id: str, event_type: str, signal_id: str,
        pool_tier: str, strategy_version: str,
        payload: Mapping[str, Any], source_batch_id: str | None = None,
        exchange_ts: datetime | None = None,
    ) -> bool:
        if not all(isinstance(v, str) and v.strip()
                   for v in (event_id, event_type, signal_id, pool_tier, strategy_version)):
            raise ValueError("shadow_event_identity_required")
        if event_type not in {"SIGNAL", "SYNTHETIC_EXECUTION", "EVALUATION", "STRATEGY_ROLLBACK"}:
            raise ValueError("unsupported_shadow_event_type")
        if exchange_ts is not None and (exchange_ts.tzinfo is None or exchange_ts.utcoffset() is None):
            raise ValueError("exchange_ts_must_be_timezone_aware")
        safe_payload = dict(payload)
        if safe_payload.get("execution_authorized_snapshot") not in (None, False, 0):
            raise ValueError("shadow_mode_cannot_snapshot_execution_authorized_true")
        safe_payload["mode"] = "SHADOW"
        safe_payload["order_submission"] = False
        safe_payload["execution_authorized_snapshot"] = False
        now = datetime.now(timezone.utc).isoformat()
        encoded = json.dumps(safe_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                """SELECT payload_json,event_type,signal_id,pool_tier,strategy_version,
                          source_batch_id,exchange_ts
                   FROM cb5m_shadow_event_v1 WHERE event_id=?""",
                (event_id,),
            ).fetchone()
            if existing:
                same = (
                    existing["payload_json"] == encoded
                    and existing["event_type"] == event_type
                    and existing["signal_id"] == signal_id
                    and existing["pool_tier"] == pool_tier
                    and existing["strategy_version"] == strategy_version
                    and existing["source_batch_id"] == source_batch_id
                    and (
                        (
                            datetime.fromisoformat(existing["exchange_ts"]).replace(microsecond=0)
                            == exchange_ts.replace(microsecond=0)
                        )
                        if existing["exchange_ts"] and exchange_ts
                        else existing["exchange_ts"] == (exchange_ts.isoformat() if exchange_ts else None)
                    )
                )
                db.execute("ROLLBACK")
                if not same:
                    raise ValueError("shadow_event_idempotency_conflict")
                return False
            db.execute("""INSERT INTO cb5m_shadow_event_v1(
                event_id,event_type,signal_id,pool_tier,strategy_version,source_batch_id,
                exchange_ts,created_at_utc,execution_authorized_snapshot,payload_json
            ) VALUES(?,?,?,?,?,?,?,?,0,?)""", (
                event_id, event_type, signal_id, pool_tier, strategy_version,
                source_batch_id, exchange_ts.isoformat() if exchange_ts else None,
                now, encoded,
            ))
            db.execute("COMMIT")
        return True

    def list_events(self, *, signal_id: str | None = None,
                    source_batch_id: str | None = None,
                    limit: int = 500, newest_first: bool = False) -> list[dict[str, Any]]:
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 5000:
            raise ValueError("limit_must_be_between_1_and_5000")
        clauses, params = [], []
        if signal_id:
            clauses.append("signal_id=?")
            params.append(signal_id)
        if source_batch_id:
            clauses.append("source_batch_id=?")
            params.append(source_batch_id)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        if not isinstance(newest_first, bool):
            raise ValueError("newest_first_must_be_boolean")
        ordering = "DESC" if newest_first else "ASC"
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM cb5m_shadow_event_v1" + where +
                f" ORDER BY created_at_utc,event_id {ordering} LIMIT ?", (*params, limit)
            ).fetchall()
        return [{
            "event_id": row["event_id"], "event_type": row["event_type"],
            "signal_id": row["signal_id"], "pool_tier": row["pool_tier"],
            "strategy_version": row["strategy_version"],
            "source_batch_id": row["source_batch_id"], "exchange_ts": row["exchange_ts"],
            "created_at_utc": row["created_at_utc"],
            "execution_authorized_snapshot": False,
            "payload": json.loads(row["payload_json"]),
        } for row in rows]


__all__ = ["CB5MShadowLedger"]
