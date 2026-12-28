"""CAS and append-only transition persistence for CB5M shadow state."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any

from backend.infrastructure.persistence.sqlite import SQLiteDatabaseTarget, strategy_v2_database_path
from backend.strategy_v2.domain.cb5m_state_machine import CB5MPhase, CB5MState, CB5MTransition


class CB5MStateConflict(RuntimeError):
    """Another worker advanced this candidate before this write."""


class SQLiteCB5MStateRepository:
    """Persist CB5M state and its transition evidence atomically in strategy_v2.db."""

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
            db.execute("""CREATE TABLE IF NOT EXISTS cb5m_state_v1(
                scope_id TEXT NOT NULL,
                strategy_id TEXT NOT NULL,
                strategy_version INTEGER NOT NULL CHECK(strategy_version > 0),
                symbol TEXT NOT NULL,
                revision INTEGER NOT NULL CHECK(revision > 0),
                state_json TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY(scope_id,strategy_id,strategy_version,symbol)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS cb5m_transition_event_v1(
                event_id TEXT PRIMARY KEY,
                scope_id TEXT NOT NULL,
                strategy_id TEXT NOT NULL,
                strategy_version INTEGER NOT NULL,
                symbol TEXT NOT NULL,
                bar_index INTEGER NOT NULL,
                bar_timestamp TEXT NOT NULL,
                phase_from TEXT NOT NULL,
                phase_to TEXT NOT NULL,
                decision TEXT NOT NULL,
                reason_code TEXT NOT NULL,
                triggered INTEGER NOT NULL CHECK(triggered IN (0,1)),
                event_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(scope_id,strategy_id,strategy_version,symbol,bar_index)
            )""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_cb5m_event_candidate
                ON cb5m_transition_event_v1(scope_id,strategy_id,strategy_version,symbol,bar_index)""")

    @staticmethod
    def _identity(state: CB5MState) -> tuple[str, str, int, str]:
        return (state.scope_id, state.strategy_id, state.strategy_version, state.symbol)

    @staticmethod
    def _encode_state(state: CB5MState) -> str:
        return json.dumps({
            "phase": state.phase.value,
            "entered_bar_index": state.entered_bar_index,
            "last_bar_index": state.last_bar_index,
            "last_bar_timestamp": state.last_bar_timestamp.isoformat() if state.last_bar_timestamp else None,
            "platform_high": state.platform_high,
            "platform_low": state.platform_low,
            "invalidation_price": state.invalidation_price,
            "breakout_high": state.breakout_high,
            "breakout_low": state.breakout_low,
            "trigger_bar_index": state.trigger_bar_index,
            "reason_code": state.reason_code,
        }, sort_keys=True, separators=(",", ":"))

    @staticmethod
    def _decode_state(identity: tuple[str, str, int, str], payload: str) -> CB5MState:
        data = json.loads(payload)
        from datetime import datetime
        return CB5MState(
            strategy_id=identity[1], strategy_version=identity[2], symbol=identity[3],
            scope_id=identity[0], phase=CB5MPhase(data["phase"]),
            entered_bar_index=data.get("entered_bar_index"),
            last_bar_index=data.get("last_bar_index"),
            last_bar_timestamp=datetime.fromisoformat(data["last_bar_timestamp"])
                if data.get("last_bar_timestamp") else None,
            platform_high=data.get("platform_high"), platform_low=data.get("platform_low"),
            invalidation_price=data.get("invalidation_price"),
            breakout_high=data.get("breakout_high"), breakout_low=data.get("breakout_low"),
            trigger_bar_index=data.get("trigger_bar_index"),
            reason_code=data.get("reason_code", "RECOVERED"),
        )

    def load(self, identity_state: CB5MState) -> tuple[CB5MState | None, int]:
        identity = self._identity(identity_state)
        with closing(self._connect()) as db:
            row = db.execute("""SELECT revision,state_json FROM cb5m_state_v1
                WHERE scope_id=? AND strategy_id=? AND strategy_version=? AND symbol=?""",
                identity).fetchone()
        if row is None:
            return None, 0
        return self._decode_state(identity, row["state_json"]), int(row["revision"])

    def commit_transition(
        self,
        previous_state: CB5MState,
        transition: CB5MTransition,
        *,
        expected_revision: int,
        event_id: str,
        bar_index: int,
        bar_timestamp: datetime,
        event_metadata: dict[str, Any] | None = None,
    ) -> int:
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("event_id_required")
        if not isinstance(expected_revision, int) or isinstance(expected_revision, bool) or expected_revision < 0:
            raise ValueError("expected_revision_must_be_non_negative")
        if bar_timestamp.tzinfo is None or bar_timestamp.utcoffset() is None:
            raise ValueError("bar_timestamp_must_be_timezone_aware")
        identity = self._identity(previous_state)
        next_state = transition.state
        if next_state.last_bar_index != bar_index or next_state.last_bar_timestamp != bar_timestamp:
            raise ValueError("event_bar_identity_must_match_persisted_state")
        if self._identity(next_state) != identity:
            raise ValueError("transition_identity_changed")
        now = datetime.now(timezone.utc).isoformat()
        event = {
            "event_id": event_id, "bar_index": bar_index,
            "bar_timestamp": bar_timestamp.isoformat(),
            "phase_from": previous_state.phase.value, "phase_to": next_state.phase.value,
            "decision": transition.decision, "reason_code": transition.reason_code,
            "triggered": bool(transition.triggered), "changed": bool(transition.changed),
            "metadata": event_metadata or {},
        }
        encoded_event = json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            prior_event = db.execute(
                "SELECT event_json FROM cb5m_transition_event_v1 WHERE event_id=?", (event_id,)
            ).fetchone()
            if prior_event is not None:
                existing = json.loads(prior_event["event_json"])
                if existing != event:
                    db.execute("ROLLBACK")
                    raise CB5MStateConflict("event_id_reused_with_different_payload")
                row = db.execute("""SELECT revision FROM cb5m_state_v1
                    WHERE scope_id=? AND strategy_id=? AND strategy_version=? AND symbol=?""",
                    identity).fetchone()
                db.execute("ROLLBACK")
                return int(row["revision"]) if row else 0

            row = db.execute("""SELECT revision FROM cb5m_state_v1
                WHERE scope_id=? AND strategy_id=? AND strategy_version=? AND symbol=?""",
                identity).fetchone()
            actual = int(row["revision"]) if row else 0
            if actual != expected_revision:
                db.execute("ROLLBACK")
                raise CB5MStateConflict(f"revision_conflict:expected={expected_revision}:actual={actual}")
            if row is None:
                db.execute("""INSERT INTO cb5m_state_v1
                    (scope_id,strategy_id,strategy_version,symbol,revision,state_json,updated_at)
                    VALUES(?,?,?,?,?,?,?)""",
                    (*identity, 1, self._encode_state(next_state), now))
                next_revision = 1
            else:
                next_revision = actual + 1
                db.execute("""UPDATE cb5m_state_v1 SET revision=?,state_json=?,updated_at=?
                    WHERE scope_id=? AND strategy_id=? AND strategy_version=? AND symbol=?""",
                    (next_revision, self._encode_state(next_state), now, *identity))
            db.execute("""INSERT INTO cb5m_transition_event_v1
                (event_id,scope_id,strategy_id,strategy_version,symbol,bar_index,bar_timestamp,
                 phase_from,phase_to,decision,reason_code,triggered,event_json,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (event_id, *identity, bar_index, bar_timestamp.isoformat(),
                 previous_state.phase.value, next_state.phase.value, transition.decision,
                 transition.reason_code, int(transition.triggered), encoded_event, now))
            db.execute("COMMIT")
        return next_revision

    def list_events(
        self, identity_state: CB5MState, *, limit: int = 100,
    ) -> list[dict[str, Any]]:
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 1000:
            raise ValueError("limit_must_be_between_1_and_1000")
        identity = self._identity(identity_state)
        with closing(self._connect()) as db:
            rows = db.execute("""SELECT event_json FROM cb5m_transition_event_v1
                WHERE scope_id=? AND strategy_id=? AND strategy_version=? AND symbol=?
                ORDER BY bar_index DESC LIMIT ?""", (*identity, limit)).fetchall()
        return [json.loads(row["event_json"]) for row in reversed(rows)]


__all__ = ["SQLiteCB5MStateRepository", "CB5MStateConflict"]
