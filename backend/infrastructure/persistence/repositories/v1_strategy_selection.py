"""SQLite repository for legacy per-combination selection runs and audit changes."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Callable

from infrastructure.persistence.sqlite import (
    SQLiteBorrowedConnectionUnitOfWork,
    execute_schema_transaction,
)
from infrastructure.persistence.sqlite.v1_database import _schema_migration_lock


_SCHEMA = """
CREATE TABLE IF NOT EXISTS strategy_combo_selection_run (
    run_id TEXT PRIMARY KEY,
    combination_id TEXT NOT NULL,
    combination_version INTEGER NOT NULL,
    selection_strategy_id TEXT NOT NULL,
    selection_version INTEGER NOT NULL,
    as_of TEXT NOT NULL,
    rule_version TEXT NOT NULL,
    market_state TEXT NOT NULL DEFAULT 'unknown',
    candidate_count INTEGER NOT NULL DEFAULT 0,
    excluded_count INTEGER NOT NULL DEFAULT 0,
    selected_count INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_combo_selection_run_latest
ON strategy_combo_selection_run(combination_id, combination_version, created_at DESC);
CREATE TABLE IF NOT EXISTS strategy_combo_selection_item (
    run_id TEXT NOT NULL,
    code TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    rank_order INTEGER NOT NULL,
    selected INTEGER NOT NULL DEFAULT 0,
    score REAL NOT NULL DEFAULT 0,
    score_parts_json TEXT NOT NULL DEFAULT '{}',
    reasons_json TEXT NOT NULL DEFAULT '[]',
    snapshot_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY(run_id, code)
);
CREATE INDEX IF NOT EXISTS idx_combo_selection_item_run_rank
ON strategy_combo_selection_item(run_id, selected DESC, rank_order);
CREATE TABLE IF NOT EXISTS strategy_combo_selection_change (
    change_id INTEGER PRIMARY KEY AUTOINCREMENT,
    combination_id TEXT NOT NULL,
    combination_version INTEGER NOT NULL,
    from_run_id TEXT,
    to_run_id TEXT NOT NULL,
    code TEXT NOT NULL,
    change_type TEXT NOT NULL,
    previous_rank INTEGER,
    new_rank INTEGER,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_combo_selection_change_scope
ON strategy_combo_selection_change(combination_id, combination_version, created_at DESC);
CREATE TRIGGER IF NOT EXISTS strategy_combo_selection_run_no_update
BEFORE UPDATE ON strategy_combo_selection_run
BEGIN SELECT RAISE(ABORT, 'V1 selection run snapshot is immutable'); END;
CREATE TRIGGER IF NOT EXISTS strategy_combo_selection_run_no_delete
BEFORE DELETE ON strategy_combo_selection_run
BEGIN SELECT RAISE(ABORT, 'V1 selection run snapshot is immutable'); END;
CREATE TRIGGER IF NOT EXISTS strategy_combo_selection_item_no_update
BEFORE UPDATE ON strategy_combo_selection_item
BEGIN SELECT RAISE(ABORT, 'V1 selection item snapshot is immutable'); END;
CREATE TRIGGER IF NOT EXISTS strategy_combo_selection_item_no_delete
BEFORE DELETE ON strategy_combo_selection_item
BEGIN SELECT RAISE(ABORT, 'V1 selection item snapshot is immutable'); END;
CREATE TRIGGER IF NOT EXISTS strategy_combo_selection_change_no_update
BEFORE UPDATE ON strategy_combo_selection_change
BEGIN SELECT RAISE(ABORT, 'V1 selection change history is immutable'); END;
CREATE TRIGGER IF NOT EXISTS strategy_combo_selection_change_no_delete
BEFORE DELETE ON strategy_combo_selection_change
BEGIN SELECT RAISE(ABORT, 'V1 selection change history is immutable'); END;
"""


class SQLiteV1StrategySelectionRepository:
    def __init__(self, connection_factory: Callable[[], sqlite3.Connection]):
        self._connection_factory = connection_factory

    def _conn(self) -> sqlite3.Connection:
        return self._connection_factory()

    def ensure_schema(self) -> None:
        def migrate(connection: sqlite3.Connection) -> None:
            columns = {
                row[1] for row in connection.execute(
                    "PRAGMA table_info(strategy_combo_selection_run)"
                ).fetchall()
            }
            if "excluded_count" not in columns:
                connection.execute(
                    "ALTER TABLE strategy_combo_selection_run "
                    "ADD COLUMN excluded_count INTEGER NOT NULL DEFAULT 0"
                )
            if "market_state" not in columns:
                connection.execute(
                    "ALTER TABLE strategy_combo_selection_run "
                    "ADD COLUMN market_state TEXT NOT NULL DEFAULT 'unknown'"
                )

        with _schema_migration_lock:
            execute_schema_transaction(
                self._conn(), _SCHEMA, migration=migrate,
            )

    def persist_run(
        self,
        run: dict,
        items: list[dict],
        selected_items: list[dict],
    ) -> dict:
        self.ensure_schema()
        with SQLiteBorrowedConnectionUnitOfWork(
            self._connection_factory,
        ) as unit_of_work:
            connection = unit_of_work.connection
            previous_run = connection.execute(
                """SELECT run_id FROM strategy_combo_selection_run
                   WHERE combination_id=? AND combination_version=?
                   ORDER BY created_at DESC LIMIT 1""",
                (run["combination_id"], int(run["combination_version"])),
            ).fetchone()
            previous_rows = connection.execute(
                """SELECT code,rank_order FROM strategy_combo_selection_item
                   WHERE run_id=? AND selected=1 ORDER BY rank_order""",
                (previous_run[0],),
            ).fetchall() if previous_run else []
            previous_ranks = {
                str(row[0]): int(row[1]) for row in previous_rows
            }
            current_ranks = {
                str(item.get("code") or ""): rank
                for rank, item in enumerate(selected_items, start=1)
            }
            current_reasons = {
                str(item.get("code") or ""): "；".join(item.get("reasons") or [])
                for item in items
            }
            connection.execute(
                """INSERT INTO strategy_combo_selection_run
                   (run_id,combination_id,combination_version,selection_strategy_id,
                    selection_version,as_of,rule_version,market_state,candidate_count,
                    excluded_count,selected_count,state,reason,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    run["run_id"], run["combination_id"],
                    int(run["combination_version"]), run["selection_strategy_id"],
                    int(run["selection_version"]), run["as_of"],
                    run["rule_version"], run["market_state"],
                    int(run["candidate_count"]), int(run["excluded_count"]),
                    int(run["selected_count"]), run["state"], run["reason"],
                    run["created_at"],
                ),
            )
            for rank, item in enumerate(items, start=1):
                is_selected = rank <= 10 and not bool(item.get("excluded"))
                connection.execute(
                    """INSERT INTO strategy_combo_selection_item
                       (run_id,code,name,rank_order,selected,score,score_parts_json,
                        reasons_json,snapshot_json)
                       VALUES(?,?,?,?,?,?,?,?,?)""",
                    (
                        run["run_id"], str(item.get("code") or ""),
                        str(item.get("name") or ""), rank,
                        1 if is_selected else 0, float(item.get("score") or 0),
                        json.dumps(
                            item.get("score_parts") or {},
                            ensure_ascii=False, sort_keys=True,
                        ),
                        json.dumps(item.get("reasons") or [], ensure_ascii=False),
                        json.dumps(
                            item, ensure_ascii=False, sort_keys=True, default=str,
                        ),
                    ),
                )
            now_created = datetime.now(timezone.utc).isoformat()
            for code in sorted(set(previous_ranks) | set(current_ranks)):
                old_rank = previous_ranks.get(code)
                new_rank = current_ranks.get(code)
                if old_rank is None:
                    change_type = "entered"
                    reason_text = "新进入组合前10名；" + current_reasons.get(code, "")
                elif new_rank is None:
                    change_type = "removed"
                    reason_text = (
                        current_reasons.get(code)
                        or "本次未进入候选范围或未达到前10名"
                    )
                elif old_rank != new_rank:
                    change_type = "rank_changed"
                    reason_text = f"排名由第{old_rank}名调整为第{new_rank}名"
                else:
                    continue
                connection.execute(
                    """INSERT INTO strategy_combo_selection_change
                       (combination_id,combination_version,from_run_id,to_run_id,
                        code,change_type,previous_rank,new_rank,reason,created_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (
                        run["combination_id"], int(run["combination_version"]),
                        previous_run[0] if previous_run else None, run["run_id"],
                        code, change_type, old_rank, new_rank, reason_text,
                        now_created,
                    ),
                )
        unchanged = sum(
            1 for code in set(previous_ranks) & set(current_ranks)
            if previous_ranks[code] == current_ranks[code]
        )
        change_count = len(set(previous_ranks) | set(current_ranks)) - unchanged
        return {
            "previous_ranks": previous_ranks,
            "current_ranks": current_ranks,
            "change_count": change_count,
        }

    def get_pool(self, combination_id: str, version: int | None = None) -> dict:
        self.ensure_schema()
        connection = self._conn()
        runs = connection.execute(
            """SELECT run_id,combination_id,combination_version,
                      selection_strategy_id,selection_version,as_of,rule_version,
                      market_state,candidate_count,excluded_count,selected_count,
                      state,reason,created_at
               FROM strategy_combo_selection_run
               WHERE combination_id=? AND (? IS NULL OR combination_version=?)
               ORDER BY created_at DESC LIMIT 30""",
            (combination_id, version, version),
        ).fetchall()
        history = [{
            "run_id": row[0], "combination_id": row[1],
            "combination_version": int(row[2]), "selection_strategy_id": row[3],
            "selection_version": int(row[4]), "as_of": row[5],
            "rule_version": row[6], "market_state": row[7],
            "candidate_count": int(row[8]), "excluded_count": int(row[9]),
            "selected_count": int(row[10]), "state": row[11],
            "reason": row[12], "created_at": row[13],
        } for row in runs]
        current = None
        if runs:
            row = runs[0]
            items = connection.execute(
                """SELECT code,name,rank_order,selected,score,score_parts_json,
                          reasons_json,snapshot_json
                   FROM strategy_combo_selection_item WHERE run_id=?
                   ORDER BY selected DESC,rank_order""",
                (row[0],),
            ).fetchall()
            current = {
                "run_id": row[0], "combination_id": row[1],
                "combination_version": int(row[2]),
                "selection_strategy_id": row[3], "selection_version": int(row[4]),
                "as_of": row[5], "rule_version": row[6], "market_state": row[7],
                "candidate_count": int(row[8]), "excluded_count": int(row[9]),
                "selected_count": int(row[10]), "state": row[11],
                "reason": row[12], "created_at": row[13],
                "items": [{
                    "code": item[0], "name": item[1], "rank": int(item[2]),
                    "selected": bool(item[3]),
                    "status": "selected" if bool(item[3]) else "excluded",
                    "score": float(item[4]), "score_parts": json.loads(item[5] or "{}"),
                    "reasons": json.loads(item[6] or "[]"),
                    "snapshot": json.loads(item[7] or "{}"),
                } for item in items],
                "selected_items": [{
                    "code": item[0], "name": item[1], "rank": int(item[2]),
                    "score": float(item[4]), "score_parts": json.loads(item[5] or "{}"),
                    "reasons": json.loads(item[6] or "[]"),
                    "snapshot": json.loads(item[7] or "{}"),
                } for item in items if bool(item[3])],
                "excluded_items": [{
                    "code": item[0], "name": item[1], "rank": int(item[2]),
                    "score": float(item[4]), "score_parts": json.loads(item[5] or "{}"),
                    "reasons": json.loads(item[6] or "[]"),
                    "snapshot": json.loads(item[7] or "{}"),
                } for item in items if not bool(item[3])],
            }
        change_rows = connection.execute(
            """SELECT change_id,from_run_id,to_run_id,code,change_type,
                      previous_rank,new_rank,reason,created_at
               FROM strategy_combo_selection_change
               WHERE combination_id=? AND (? IS NULL OR combination_version=?)
               ORDER BY created_at DESC,change_id DESC LIMIT 200""",
            (combination_id, version, version),
        ).fetchall()
        changes = [{
            "change_id": int(row[0]), "from_run_id": row[1], "to_run_id": row[2],
            "code": row[3], "change_type": row[4], "previous_rank": row[5],
            "new_rank": row[6], "reason": row[7], "created_at": row[8],
        } for row in change_rows]
        return {"current": current, "history": history, "changes": changes}

    def get_run_for_review(self, combination_id: str, run_id: str):
        self.ensure_schema()
        connection = self._conn()
        run = connection.execute(
            """SELECT combination_version,as_of,selected_count,state,market_state
               FROM strategy_combo_selection_run
               WHERE run_id=? AND combination_id=?""",
            (run_id, combination_id),
        ).fetchone()
        if not run:
            return None, []
        rows = connection.execute(
            """SELECT code,selected,rank_order,score,snapshot_json
               FROM strategy_combo_selection_item WHERE run_id=? ORDER BY rank_order""",
            (run_id,),
        ).fetchall()
        candidates = []
        for row in rows:
            snapshot = json.loads(row[4] or "{}")
            candidates.append({
                "code": row[0], "selected": bool(row[1]), "rank": int(row[2]),
                "score": float(row[3]), "snapshot": snapshot,
            })
        return run, candidates


__all__ = ["SQLiteV1StrategySelectionRepository"]
