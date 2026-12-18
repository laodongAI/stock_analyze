"""CAS-backed persistence for run-scoped Bar confirmation/cooldown state."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import json
import sqlite3
from typing import Any

from backend.infrastructure.persistence.sqlite import SQLiteDatabaseTarget, strategy_v2_database_path
from backend.strategy_v2.domain.bar_signal_state import BarSignalState


class SignalStateConflict(RuntimeError):
    pass


class SQLiteBarSignalStateRepository:
    """Persist run-scoped state in strategy_v2.db; never touches the V1 market database."""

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
            db.execute("""CREATE TABLE IF NOT EXISTS strategy_bar_signal_state_v2(
                scope_id TEXT NOT NULL,
                strategy_id TEXT NOT NULL,
                strategy_version INTEGER NOT NULL,
                symbol TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                signal_key TEXT NOT NULL,
                revision INTEGER NOT NULL CHECK(revision > 0),
                state_json TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY(scope_id,strategy_id,strategy_version,symbol,timeframe,signal_key)
            )""")

    @staticmethod
    def _identity(state: BarSignalState) -> tuple[str, str, int, str, str, str]:
        return (state.scope_id, state.strategy_id, state.strategy_version, state.symbol,
                state.timeframe, state.signal_key)

    @staticmethod
    def _encode(state: BarSignalState) -> str:
        return json.dumps({
            "consecutive_true_bars": state.consecutive_true_bars,
            "cooldown_remaining_bars": state.cooldown_remaining_bars,
            "last_bar_timestamp": state.last_bar_timestamp.isoformat() if state.last_bar_timestamp else None,
            "last_bar_index": state.last_bar_index,
            "last_truth": state.last_truth,
        }, sort_keys=True, separators=(",", ":"))

    @staticmethod
    def _decode(identity: tuple, payload: str) -> BarSignalState:
        data = json.loads(payload)
        return BarSignalState(
            identity[1], identity[2], identity[3], identity[4], identity[5],
            int(data["consecutive_true_bars"]), int(data["cooldown_remaining_bars"]),
            datetime.fromisoformat(data["last_bar_timestamp"]) if data.get("last_bar_timestamp") else None,
            data.get("last_bar_index"), data.get("last_truth"), identity[0],
        )

    def load(self, state: BarSignalState) -> tuple[BarSignalState | None, int]:
        identity = self._identity(state)
        with closing(self._connect()) as db:
            row = db.execute("""SELECT revision,state_json FROM strategy_bar_signal_state_v2
                WHERE scope_id=? AND strategy_id=? AND strategy_version=? AND symbol=? AND timeframe=? AND signal_key=?""",
                identity).fetchone()
        if row is None:
            return None, 0
        return self._decode(identity, row["state_json"]), int(row["revision"])

    def save(self, state: BarSignalState, *, expected_revision: int) -> int:
        if not isinstance(expected_revision, int) or isinstance(expected_revision, bool) or expected_revision < 0:
            raise ValueError("expected_revision must be a non-negative integer")
        identity = self._identity(state)
        now = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT revision FROM strategy_bar_signal_state_v2
                WHERE scope_id=? AND strategy_id=? AND strategy_version=? AND symbol=? AND timeframe=? AND signal_key=?""",
                identity).fetchone()
            actual = int(row["revision"]) if row else 0
            if actual != expected_revision:
                db.execute("ROLLBACK")
                raise SignalStateConflict(f"signal state revision changed: expected {expected_revision}, actual {actual}")
            next_revision = actual + 1
            if row is None:
                db.execute("""INSERT INTO strategy_bar_signal_state_v2
                    (scope_id,strategy_id,strategy_version,symbol,timeframe,signal_key,revision,state_json,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?)""",
                    (*identity, next_revision, self._encode(state), now))
            else:
                db.execute("""UPDATE strategy_bar_signal_state_v2 SET revision=?,state_json=?,updated_at=?
                    WHERE scope_id=? AND strategy_id=? AND strategy_version=? AND symbol=? AND timeframe=? AND signal_key=?""",
                    (next_revision, self._encode(state), now, *identity))
            db.execute("COMMIT")
        return next_revision


__all__ = ["SQLiteBarSignalStateRepository", "SignalStateConflict"]
