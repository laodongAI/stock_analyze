"""Append-only multi-symbol monitor-pool snapshots and membership transitions."""
from __future__ import annotations

from backend.strategy_v2.application.errors import MonitorPoolError


from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import uuid
from typing import Any, Mapping, Sequence

from backend.strategy_v2.infrastructure.strategy_repository import canonical_json, content_hash
from infrastructure.persistence.sqlite import (
    SQLiteDatabaseTarget,
    execute_schema_transaction,
    strategy_v2_database_path,
)


class MonitorPoolRepository:
    STATUSES = {"selected", "excluded", "blocked", "uncovered"}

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
            CREATE TABLE IF NOT EXISTS strategy_monitor_pool_snapshots(
              pool_snapshot_id TEXT PRIMARY KEY, pool_id TEXT NOT NULL,
              run_id TEXT, strategy_snapshot_id TEXT, as_of TEXT NOT NULL,
              source TEXT NOT NULL, universe_revision TEXT NOT NULL,
              member_count INTEGER NOT NULL, snapshot_hash TEXT NOT NULL,
              created_at TEXT NOT NULL,
              UNIQUE(pool_id,as_of,snapshot_hash));
            CREATE INDEX IF NOT EXISTS idx_monitor_pool_history
              ON strategy_monitor_pool_snapshots(pool_id,as_of);
            CREATE TABLE IF NOT EXISTS strategy_monitor_pool_members(
              pool_snapshot_id TEXT NOT NULL, symbol TEXT NOT NULL,
              membership TEXT NOT NULL, score REAL, rank INTEGER,
              reason_code TEXT, reasons_json TEXT NOT NULL,
              evidence_json TEXT NOT NULL, member_hash TEXT NOT NULL,
              PRIMARY KEY(pool_snapshot_id,symbol),
              FOREIGN KEY(pool_snapshot_id)
                REFERENCES strategy_monitor_pool_snapshots(pool_snapshot_id));
            CREATE TABLE IF NOT EXISTS strategy_monitor_pool_transitions(
              transition_id TEXT PRIMARY KEY, pool_snapshot_id TEXT NOT NULL,
              symbol TEXT NOT NULL, transition_type TEXT NOT NULL,
              previous_membership TEXT, current_membership TEXT,
              previous_member_hash TEXT, current_member_hash TEXT,
              transition_json TEXT NOT NULL, created_at TEXT NOT NULL,
              FOREIGN KEY(pool_snapshot_id)
                REFERENCES strategy_monitor_pool_snapshots(pool_snapshot_id));
            CREATE INDEX IF NOT EXISTS idx_monitor_pool_transitions
              ON strategy_monitor_pool_transitions(pool_snapshot_id,symbol);
            CREATE TRIGGER IF NOT EXISTS monitor_pool_snapshots_no_update
              BEFORE UPDATE ON strategy_monitor_pool_snapshots
              BEGIN SELECT RAISE(ABORT,'monitor pool snapshots are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS monitor_pool_snapshots_no_delete
              BEFORE DELETE ON strategy_monitor_pool_snapshots
              BEGIN SELECT RAISE(ABORT,'monitor pool snapshots are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS monitor_pool_members_no_update
              BEFORE UPDATE ON strategy_monitor_pool_members
              BEGIN SELECT RAISE(ABORT,'monitor pool members are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS monitor_pool_members_no_delete
              BEFORE DELETE ON strategy_monitor_pool_members
              BEGIN SELECT RAISE(ABORT,'monitor pool members are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS monitor_pool_transitions_no_update
              BEFORE UPDATE ON strategy_monitor_pool_transitions
              BEGIN SELECT RAISE(ABORT,'monitor pool transitions are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS monitor_pool_transitions_no_delete
              BEFORE DELETE ON strategy_monitor_pool_transitions
              BEGIN SELECT RAISE(ABORT,'monitor pool transitions are immutable'); END;
            """)

    @staticmethod
    def _normalize_member(item: Mapping[str, Any]) -> dict[str, Any]:
        symbol = str(item.get("symbol") or "").strip()
        membership = str(item.get("membership") or "")
        if not symbol or membership not in MonitorPoolRepository.STATUSES:
            raise MonitorPoolError("成员必须提供 symbol 和有效 membership")
        score = item.get("score")
        if score is not None and (
            isinstance(score, bool) or not isinstance(score, (int, float))
        ):
            raise MonitorPoolError(f"{symbol} score 必须是数值或 null")
        rank = item.get("rank")
        if rank is not None and (
            isinstance(rank, bool) or not isinstance(rank, int) or rank < 1
        ):
            raise MonitorPoolError(f"{symbol} rank 必须是正整数或 null")
        reasons = item.get("reasons", [])
        evidence = item.get("evidence", {})
        if not isinstance(reasons, list) or not isinstance(evidence, Mapping):
            raise MonitorPoolError(f"{symbol} reasons/evidence 类型无效")
        body = {
            "symbol": symbol, "membership": membership,
            "score": float(score) if score is not None else None,
            "rank": rank,
            "reason_code": str(item.get("reason_code") or "") or None,
            "reasons": reasons, "evidence": dict(evidence),
        }
        body["member_hash"] = content_hash(body)
        return body

    def record_snapshot(
        self, *, pool_id: str, as_of: str, source: str,
        universe_revision: str, members: Sequence[Mapping[str, Any]],
        run_id: str | None = None, strategy_snapshot_id: str | None = None,
    ) -> dict[str, Any]:
        for value, label in ((pool_id, "pool_id"), (as_of, "as_of"),
                             (source, "source"), (universe_revision, "universe_revision")):
            if not isinstance(value, str) or not value.strip():
                raise MonitorPoolError(f"{label} 必填")
        try:
            stamp = datetime.fromisoformat(as_of.replace("Z", "+00:00"))
        except ValueError as exc:
            raise MonitorPoolError("as_of 必须是 ISO-8601 时间") from exc
        if stamp.tzinfo is None:
            raise MonitorPoolError("as_of 必须包含时区")
        as_of = stamp.astimezone(timezone.utc).isoformat()
        if not members:
            raise MonitorPoolError("监控池快照不允许空成员集合；空池必须显式使用单独的 universe-empty 事件")
        normalized = [self._normalize_member(item) for item in members]
        symbols = [item["symbol"] for item in normalized]
        if len(set(symbols)) != len(symbols):
            raise MonitorPoolError("同一监控池快照存在重复 symbol")
        normalized.sort(key=lambda item: item["symbol"])
        payload = {
            "pool_id": pool_id, "as_of": as_of, "source": source,
            "universe_revision": universe_revision,
            "run_id": run_id, "strategy_snapshot_id": strategy_snapshot_id,
            "members": normalized,
        }
        digest = content_hash(payload)
        snapshot_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{pool_id}:{as_of}:{digest}"))
        created_at = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM strategy_monitor_pool_snapshots WHERE pool_snapshot_id=?",
                (snapshot_id,),
            ).fetchone()
            if existing:
                db.execute("COMMIT")
                return self.get_snapshot(snapshot_id)
            previous = db.execute(
                """SELECT pool_snapshot_id FROM strategy_monitor_pool_snapshots
                   WHERE pool_id=? AND as_of<? ORDER BY as_of DESC,created_at DESC LIMIT 1""",
                (pool_id, as_of),
            ).fetchone()
            previous_members: dict[str, dict[str, Any]] = {}
            if previous:
                rows = db.execute(
                    """SELECT symbol,membership,member_hash FROM strategy_monitor_pool_members
                       WHERE pool_snapshot_id=?""", (previous["pool_snapshot_id"],),
                ).fetchall()
                previous_members = {row["symbol"]: dict(row) for row in rows}
            db.execute(
                """INSERT INTO strategy_monitor_pool_snapshots
                   (pool_snapshot_id,pool_id,run_id,strategy_snapshot_id,as_of,source,
                    universe_revision,member_count,snapshot_hash,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (snapshot_id,pool_id,run_id,strategy_snapshot_id,as_of,source,
                 universe_revision,len(normalized),digest,created_at),
            )
            for member in normalized:
                db.execute(
                    """INSERT INTO strategy_monitor_pool_members
                       (pool_snapshot_id,symbol,membership,score,rank,reason_code,
                        reasons_json,evidence_json,member_hash)
                       VALUES(?,?,?,?,?,?,?,?,?)""",
                    (snapshot_id,member["symbol"],member["membership"],member["score"],
                     member["rank"],member["reason_code"],canonical_json(member["reasons"]),
                     canonical_json(member["evidence"]),member["member_hash"]),
                )
            current_by_symbol = {item["symbol"]: item for item in normalized}
            transitions = []
            for symbol in sorted(set(previous_members) | set(current_by_symbol)):
                before = previous_members.get(symbol)
                after = current_by_symbol.get(symbol)
                if before is None:
                    kind = "added"
                elif after is None:
                    kind = "removed"
                elif before["membership"] != after["membership"]:
                    kind = "membership_changed"
                elif before["member_hash"] != after["member_hash"]:
                    kind = "attributes_changed"
                else:
                    continue
                transition = {
                    "symbol": symbol, "transition_type": kind,
                    "previous_membership": before["membership"] if before else None,
                    "current_membership": after["membership"] if after else None,
                    "previous_member_hash": before["member_hash"] if before else None,
                    "current_member_hash": after["member_hash"] if after else None,
                    "previous_snapshot_id": previous["pool_snapshot_id"] if previous else None,
                }
                transition_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{snapshot_id}:{symbol}:{kind}"))
                db.execute(
                    """INSERT INTO strategy_monitor_pool_transitions
                       (transition_id,pool_snapshot_id,symbol,transition_type,
                        previous_membership,current_membership,previous_member_hash,
                        current_member_hash,transition_json,created_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (transition_id,snapshot_id,symbol,kind,
                     transition["previous_membership"],transition["current_membership"],
                     transition["previous_member_hash"],transition["current_member_hash"],
                     canonical_json(transition),created_at),
                )
                transitions.append(transition)
            db.execute("COMMIT")
        return self.get_snapshot(snapshot_id)

    def get_snapshot(self, pool_snapshot_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT * FROM strategy_monitor_pool_snapshots WHERE pool_snapshot_id=?",
                (pool_snapshot_id,),
            ).fetchone()
            if row is None:
                return None
            members = db.execute(
                """SELECT symbol,membership,score,rank,reason_code,reasons_json,
                          evidence_json,member_hash FROM strategy_monitor_pool_members
                   WHERE pool_snapshot_id=? ORDER BY rank IS NULL,rank,symbol""",
                (pool_snapshot_id,),
            ).fetchall()
            transitions = db.execute(
                """SELECT transition_json FROM strategy_monitor_pool_transitions
                   WHERE pool_snapshot_id=? ORDER BY symbol""", (pool_snapshot_id,),
            ).fetchall()
        member_values = []
        for item in members:
            value = dict(item)
            value["reasons"] = json.loads(value.pop("reasons_json"))
            value["evidence"] = json.loads(value.pop("evidence_json"))
            member_values.append(value)
        return {
            **dict(row), "members": member_values,
            "transitions": [json.loads(item["transition_json"]) for item in transitions],
        }

    def list_snapshots(self, pool_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            rows = db.execute(
                """SELECT pool_snapshot_id,pool_id,run_id,strategy_snapshot_id,as_of,
                          source,universe_revision,member_count,snapshot_hash,created_at
                   FROM strategy_monitor_pool_snapshots WHERE pool_id=?
                   ORDER BY as_of DESC LIMIT ?""",
                (pool_id,max(1,min(int(limit),200))),
            ).fetchall()
        return [dict(row) for row in rows]
