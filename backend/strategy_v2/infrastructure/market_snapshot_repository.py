"""Immutable persistence for unified market and candidate-universe snapshots."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any, Mapping

from backend.infrastructure.persistence.sqlite import (
    SQLiteDatabaseTarget, execute_schema_transaction, strategy_v2_database_path,
)
from backend.strategy_v2.infrastructure.strategy_repository import canonical_json


class MarketSnapshotConflict(RuntimeError):
    """An immutable snapshot identity was reused for different content."""


def _digest(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json(dict(payload)).encode("utf-8")).hexdigest()


class MarketSnapshotRepository:
    """Persist immutable market identity and candidate output in the Strategy V2 DB.

    The market payload must carry source revisions supplied by the data adapters.
    This repository never fabricates a revision or promotes an incomplete snapshot.
    """

    def __init__(self, database_path: str | None = None) -> None:
        self._target = SQLiteDatabaseTarget(strategy_v2_database_path(database_path))
        self.database_path = self._target.database
        if self._target.is_memory:
            raise ValueError("market snapshot persistence requires a file-backed database")
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def _connect(self) -> sqlite3.Connection:
        return self._target.connect(timeout=15, isolation_level=None,
                                    busy_timeout_ms=15000, foreign_keys=True)

    def initialize(self) -> None:
        with closing(self._connect()) as db:
            execute_schema_transaction(db, """
            CREATE TABLE IF NOT EXISTS strategy_market_snapshots(
              market_snapshot_id TEXT PRIMARY KEY,
              as_of TEXT NOT NULL,
              universe_snapshot_id TEXT NOT NULL,
              source_revisions_json TEXT NOT NULL,
              feature_contract_json TEXT NOT NULL,
              payload_json TEXT NOT NULL,
              content_sha256 TEXT NOT NULL,
              created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_market_snapshots_asof
              ON strategy_market_snapshots(as_of,market_snapshot_id);
            CREATE TABLE IF NOT EXISTS strategy_candidate_snapshots(
              candidate_universe_snapshot_id TEXT PRIMARY KEY,
              market_snapshot_id TEXT NOT NULL
                REFERENCES strategy_market_snapshots(market_snapshot_id),
              as_of TEXT NOT NULL,
              candidate_count INTEGER NOT NULL,
              excluded_count INTEGER NOT NULL,
              payload_json TEXT NOT NULL,
              content_sha256 TEXT NOT NULL,
              created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_candidate_snapshots_market
              ON strategy_candidate_snapshots(market_snapshot_id,as_of);
            CREATE TRIGGER IF NOT EXISTS market_snapshots_no_update
              BEFORE UPDATE ON strategy_market_snapshots
              BEGIN SELECT RAISE(ABORT,'market snapshots are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS market_snapshots_no_delete
              BEFORE DELETE ON strategy_market_snapshots
              BEGIN SELECT RAISE(ABORT,'market snapshots are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS candidate_snapshots_no_update
              BEFORE UPDATE ON strategy_candidate_snapshots
              BEGIN SELECT RAISE(ABORT,'candidate snapshots are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS candidate_snapshots_no_delete
              BEFORE DELETE ON strategy_candidate_snapshots
              BEGIN SELECT RAISE(ABORT,'candidate snapshots are immutable'); END;
            """)

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def persist_market_snapshot(
        self, *, market_snapshot_id: str, as_of: str,
        universe_snapshot_id: str, source_revisions: Mapping[str, Any],
        feature_contract: Mapping[str, Any], payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        if not market_snapshot_id or not universe_snapshot_id or not as_of:
            raise ValueError("market snapshot identity fields are required")
        if payload.get("market_snapshot_id") != market_snapshot_id:
            raise ValueError("market snapshot payload identity mismatch")
        if payload.get("as_of") != as_of:
            raise ValueError("market snapshot payload as_of mismatch")
        if not isinstance(source_revisions, Mapping) or not source_revisions:
            raise ValueError("source revisions are required for replayable market snapshots")
        if any(value in (None, "") for value in source_revisions.values()):
            raise ValueError("market snapshot contains an empty source revision")
        record = {
            "market_snapshot_id": market_snapshot_id, "as_of": as_of,
            "universe_snapshot_id": universe_snapshot_id,
            "source_revisions": dict(source_revisions),
            "feature_contract": dict(feature_contract), "payload": dict(payload),
        }
        digest = _digest(record)
        now = self._now()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT content_sha256 FROM strategy_market_snapshots WHERE market_snapshot_id=?",
                (market_snapshot_id,),
            ).fetchone()
            if existing:
                if existing["content_sha256"] != digest:
                    raise MarketSnapshotConflict("market_snapshot_id reused with different content")
                db.execute("COMMIT")
                return {"market_snapshot_id": market_snapshot_id,
                        "content_sha256": digest, "idempotent_replay": True}
            db.execute(
                """INSERT INTO strategy_market_snapshots
                   (market_snapshot_id,as_of,universe_snapshot_id,source_revisions_json,
                    feature_contract_json,payload_json,content_sha256,created_at)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (market_snapshot_id, as_of, universe_snapshot_id,
                 canonical_json(dict(source_revisions)), canonical_json(dict(feature_contract)),
                 canonical_json(dict(payload)), digest, now),
            )
            db.execute("COMMIT")
        return {"market_snapshot_id": market_snapshot_id,
                "content_sha256": digest, "idempotent_replay": False}

    def persist_candidate_snapshot(self, snapshot: Mapping[str, Any]) -> dict[str, Any]:
        market_id = str(snapshot.get("market_snapshot_id") or "")
        candidate_id = str(snapshot.get("candidate_universe_snapshot_id") or "")
        as_of = str(snapshot.get("as_of") or "")
        if not market_id or not candidate_id or not as_of:
            raise ValueError("candidate snapshot identity fields are required")
        if not isinstance(snapshot.get("candidates"), list):
            raise ValueError("candidate snapshot candidates must be a list")
        payload = dict(snapshot)
        digest = _digest(payload)
        now = self._now()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            market = db.execute(
                "SELECT as_of FROM strategy_market_snapshots WHERE market_snapshot_id=?",
                (market_id,),
            ).fetchone()
            if market is None or market["as_of"] != as_of:
                raise MarketSnapshotConflict("candidate snapshot has no matching persisted market snapshot")
            existing = db.execute(
                "SELECT content_sha256 FROM strategy_candidate_snapshots WHERE candidate_universe_snapshot_id=?",
                (candidate_id,),
            ).fetchone()
            if existing:
                if existing["content_sha256"] != digest:
                    raise MarketSnapshotConflict("candidate snapshot identity reused with different content")
                db.execute("COMMIT")
                return {"candidate_universe_snapshot_id": candidate_id,
                        "content_sha256": digest, "idempotent_replay": True}
            db.execute(
                """INSERT INTO strategy_candidate_snapshots
                   (candidate_universe_snapshot_id,market_snapshot_id,as_of,candidate_count,
                    excluded_count,payload_json,content_sha256,created_at)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (candidate_id, market_id, as_of, len(snapshot["candidates"]),
                 int(snapshot.get("excluded_count") or 0), canonical_json(payload), digest, now),
            )
            db.execute("COMMIT")
        return {"candidate_universe_snapshot_id": candidate_id,
                "content_sha256": digest, "idempotent_replay": False}

    def load_candidate_snapshot(self, candidate_snapshot_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as db:
            row = db.execute(
                """SELECT payload_json,content_sha256 FROM strategy_candidate_snapshots
                   WHERE candidate_universe_snapshot_id=?""", (candidate_snapshot_id,),
            ).fetchone()
        if row is None:
            return None
        payload = json.loads(row["payload_json"])
        if _digest(payload) != row["content_sha256"]:
            raise RuntimeError("candidate snapshot content hash mismatch")
        return payload

    def load_market_snapshot(self, market_snapshot_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as db:
            row = db.execute(
                """SELECT as_of,universe_snapshot_id,source_revisions_json,
                          feature_contract_json,payload_json,content_sha256
                   FROM strategy_market_snapshots WHERE market_snapshot_id=?""",
                (market_snapshot_id,),
            ).fetchone()
        if row is None:
            return None
        record = {
            "market_snapshot_id": market_snapshot_id, "as_of": row["as_of"],
            "universe_snapshot_id": row["universe_snapshot_id"],
            "source_revisions": json.loads(row["source_revisions_json"]),
            "feature_contract": json.loads(row["feature_contract_json"]),
            "payload": json.loads(row["payload_json"]),
        }
        if _digest(record) != row["content_sha256"]:
            raise RuntimeError("market snapshot content hash mismatch")
        return record


__all__ = ["MarketSnapshotConflict", "MarketSnapshotRepository"]
