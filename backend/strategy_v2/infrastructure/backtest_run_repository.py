"""Persistent backtest run lifecycle and append-only audit events."""
from __future__ import annotations


from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import uuid
from typing import Any, Mapping

from backend.strategy_v2.infrastructure.strategy_repository import canonical_json, content_hash
from infrastructure.persistence.sqlite import (
    SQLiteDatabaseTarget,
    connect_sqlite,
    execute_schema_transaction,
    strategy_v2_database_path,
)


class BacktestRunError(RuntimeError):
    pass


class BacktestRunConflict(BacktestRunError):
    pass


class BacktestRunRepository:
    """Mutable run projection backed by immutable lifecycle events."""

    _TRANSITIONS = {
        "created": {"running", "blocked", "failed"},
        "running": {"completed", "blocked", "failed"},
        "completed": set(),
        "blocked": set(),
        "failed": set(),
    }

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
            CREATE TABLE IF NOT EXISTS strategy_backtest_runs(
              run_id TEXT PRIMARY KEY, snapshot_id TEXT NOT NULL, suite_hash TEXT NOT NULL,
              request_json TEXT NOT NULL, request_hash TEXT NOT NULL,
              status TEXT NOT NULL, account_id TEXT, report_id TEXT,
              result_json TEXT NOT NULL DEFAULT '{}', error_code TEXT, error_message TEXT,
              created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT);
            CREATE INDEX IF NOT EXISTS idx_backtest_runs_snapshot
              ON strategy_backtest_runs(snapshot_id,created_at);
            CREATE TABLE IF NOT EXISTS strategy_backtest_run_events(
              event_id TEXT PRIMARY KEY, run_id TEXT NOT NULL,
              event_type TEXT NOT NULL, payload_json TEXT NOT NULL,
              created_at TEXT NOT NULL,
              FOREIGN KEY(run_id) REFERENCES strategy_backtest_runs(run_id));
            CREATE INDEX IF NOT EXISTS idx_backtest_run_events
              ON strategy_backtest_run_events(run_id,created_at);
            CREATE TABLE IF NOT EXISTS strategy_backtest_decision_evidence(
              evidence_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, snapshot_id TEXT NOT NULL,
              symbol TEXT NOT NULL, timeframe TEXT NOT NULL, bar_timestamp TEXT NOT NULL,
              payload_json TEXT NOT NULL, payload_hash TEXT NOT NULL, created_at TEXT NOT NULL,
              UNIQUE(run_id,symbol,timeframe,bar_timestamp),
              FOREIGN KEY(run_id) REFERENCES strategy_backtest_runs(run_id));
            CREATE TRIGGER IF NOT EXISTS backtest_decision_evidence_no_update
              BEFORE UPDATE ON strategy_backtest_decision_evidence
              BEGIN SELECT RAISE(ABORT,'backtest decision evidence is immutable'); END;
            CREATE TRIGGER IF NOT EXISTS backtest_decision_evidence_no_delete
              BEFORE DELETE ON strategy_backtest_decision_evidence
              BEGIN SELECT RAISE(ABORT,'backtest decision evidence is immutable'); END;
            CREATE INDEX IF NOT EXISTS idx_backtest_decision_evidence_run
              ON strategy_backtest_decision_evidence(run_id,bar_timestamp);
            CREATE TRIGGER IF NOT EXISTS backtest_run_events_no_update
              BEFORE UPDATE ON strategy_backtest_run_events
              BEGIN SELECT RAISE(ABORT,'backtest run events are append-only'); END;
            CREATE TRIGGER IF NOT EXISTS backtest_run_events_no_delete
              BEFORE DELETE ON strategy_backtest_run_events
              BEGIN SELECT RAISE(ABORT,'backtest run events are append-only'); END;
            """)

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _event(db: sqlite3.Connection, run_id: str, event_type: str,
               payload: Mapping[str, Any]) -> None:
        db.execute(
            "INSERT INTO strategy_backtest_run_events VALUES(?,?,?,?,?)",
            (str(uuid.uuid4()), run_id, event_type, canonical_json(payload),
             BacktestRunRepository._now()),
        )

    def create_run(self, *, run_id: str, snapshot_id: str, suite_hash: str,
                   request: Mapping[str, Any]) -> dict[str, Any]:
        if not all(isinstance(value, str) and value.strip()
                   for value in (run_id, snapshot_id, suite_hash)):
            raise ValueError("run_id、snapshot_id 和 suite_hash 必填")
        if not isinstance(request, Mapping) or not request:
            raise ValueError("回测运行请求不能为空")
        payload = dict(request)
        digest = content_hash({
            "snapshot_id": snapshot_id, "suite_hash": suite_hash, "request": payload,
        })
        now = self._now()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM strategy_backtest_runs WHERE run_id=?", (run_id,)
            ).fetchone()
            if existing is not None:
                if existing["request_hash"] != digest:
                    raise BacktestRunConflict("run_id 已被不同回测请求占用")
                raise BacktestRunConflict(
                    f"run_id 已存在，当前状态为 {existing['status']}；请查询既有运行，不得重复执行"
                )
            db.execute(
                """INSERT INTO strategy_backtest_runs
                   (run_id,snapshot_id,suite_hash,request_json,request_hash,status,created_at)
                   VALUES(?,?,?,?,?,'created',?)""",
                (run_id, snapshot_id, suite_hash, canonical_json(payload), digest, now),
            )
            self._event(db, run_id, "RUN_CREATED", {
                "snapshot_id": snapshot_id, "suite_hash": suite_hash,
                "request_hash": digest,
            })
            db.execute("COMMIT")
        return self.get_run(run_id)

    def transition(self, run_id: str, status: str, *,
                   account_id: str | None = None, report_id: str | None = None,
                   result: Mapping[str, Any] | None = None,
                   error_code: str | None = None, error_message: str | None = None) -> dict[str, Any]:
        if status not in self._TRANSITIONS:
            raise ValueError(f"无效的回测运行状态: {status}")
        now = self._now()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM strategy_backtest_runs WHERE run_id=?", (run_id,)
            ).fetchone()
            if row is None:
                raise BacktestRunError(f"回测运行不存在: {run_id}")
            previous = row["status"]
            if status not in self._TRANSITIONS[previous]:
                raise BacktestRunConflict(f"非法状态迁移: {previous} -> {status}")
            started_at = row["started_at"] or (now if status == "running" else None)
            finished_at = now if status in {"completed", "blocked", "failed"} else None
            merged_result = json.loads(row["result_json"])
            if result is not None:
                merged_result.update(dict(result))
            db.execute(
                """UPDATE strategy_backtest_runs SET status=?,account_id=COALESCE(?,account_id),
                   report_id=COALESCE(?,report_id),result_json=?,error_code=?,error_message=?,
                   started_at=?,finished_at=? WHERE run_id=?""",
                (status, account_id, report_id, canonical_json(merged_result),
                 error_code, error_message, started_at, finished_at, run_id),
            )
            self._event(db, run_id, f"RUN_{status.upper()}", {
                "from": previous, "to": status, "account_id": account_id,
                "report_id": report_id, "result": dict(result or {}),
                "error_code": error_code, "error_message": error_message,
            })
            db.execute("COMMIT")
        return self.get_run(run_id)

    def append_decision_evidence(
        self, *, run_id: str, snapshot_id: str, symbol: str, timeframe: str,
        bar_timestamp: str, payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Persist one immutable, point-in-time V2 decision and feature snapshot."""
        required = (run_id, snapshot_id, symbol, timeframe, bar_timestamp)
        if any(not isinstance(value, str) or not value.strip() for value in required):
            raise ValueError("decision evidence identity fields are required")
        if not isinstance(payload, Mapping) or not payload:
            raise ValueError("decision evidence payload must be a non-empty mapping")
        try:
            stamp = datetime.fromisoformat(bar_timestamp.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("decision evidence bar_timestamp must be ISO-8601") from exc
        if stamp.tzinfo is None:
            raise ValueError("decision evidence bar_timestamp must include timezone")
        canonical = canonical_json(dict(payload))
        digest = content_hash(dict(payload))
        evidence_id = str(uuid.uuid4())
        created_at = self._now()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            run = db.execute(
                "SELECT snapshot_id,status FROM strategy_backtest_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
            if run is None or run["snapshot_id"] != snapshot_id:
                raise BacktestRunError("decision evidence run/snapshot binding mismatch")
            if run["status"] != "running":
                raise BacktestRunConflict("decision evidence can only be appended while run is running")
            existing = db.execute(
                """SELECT * FROM strategy_backtest_decision_evidence
                   WHERE run_id=? AND symbol=? AND timeframe=? AND bar_timestamp=?""",
                (run_id, symbol, timeframe, bar_timestamp),
            ).fetchone()
            if existing is not None:
                if existing["payload_hash"] != digest:
                    raise BacktestRunConflict("同一决策 Bar 已存在不同内容的不可变证据")
                db.execute("COMMIT")
                return {**dict(existing), "payload": json.loads(existing["payload_json"])}
            db.execute(
                """INSERT INTO strategy_backtest_decision_evidence
                   (evidence_id,run_id,snapshot_id,symbol,timeframe,bar_timestamp,
                    payload_json,payload_hash,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                (evidence_id, run_id, snapshot_id, symbol, timeframe, bar_timestamp,
                 canonical, digest, created_at),
            )
            self._event(db, run_id, "DECISION_EVIDENCE_RECORDED", {
                "evidence_id": evidence_id, "snapshot_id": snapshot_id,
                "symbol": symbol, "timeframe": timeframe,
                "bar_timestamp": bar_timestamp, "payload_hash": digest,
            })
            native = payload.get("v2_native_decision", {})
            native = native if isinstance(native, Mapping) else {}
            truth = native.get("truth", {})
            truth = truth if isinstance(truth, Mapping) else {}
            decision = payload.get("decision", {})
            decision = decision if isinstance(decision, Mapping) else {}
            reasons = native.get("reasons", {})
            reasons = reasons if isinstance(reasons, Mapping) else {}
            signal = native.get("signal") or decision.get("signal")
            reason_code = native.get("reason_code") or decision.get("reason_code")
            position_before = native.get("position_quantity_before_decision", 0)
            self._event(db, run_id, "DECISION_EVALUATED", {
                "evidence_id": evidence_id, "symbol": symbol,
                "bar_timestamp": bar_timestamp, "signal": signal,
                "reason_code": reason_code, "truth": dict(truth),
            })
            selection_truth = truth.get("selection")
            self._event(db, run_id, "MONITOR_POOL_MEMBERSHIP_OBSERVED", {
                "evidence_id": evidence_id, "symbol": symbol,
                "bar_timestamp": bar_timestamp,
                "pool_scope": "single_symbol_backtest",
                "membership": (
                    "selected" if selection_truth == "true"
                    else "excluded" if selection_truth == "false"
                    else "unknown"
                ),
                "selection_truth": selection_truth,
                "reason": reasons.get("selection"),
            })
            if signal == "BLOCKED" and position_before == 0:
                self._event(db, run_id, "BUY_BLOCKED", {
                    "evidence_id": evidence_id, "symbol": symbol,
                    "bar_timestamp": bar_timestamp, "reason_code": reason_code,
                    "reason": native.get("reason") or decision.get("reason"),
                    "buy_truth": truth.get("buy"),
                    "risk_truth": truth.get("risk"),
                })
            db.execute("COMMIT")
        return {
            "evidence_id": evidence_id, "run_id": run_id, "snapshot_id": snapshot_id,
            "symbol": symbol, "timeframe": timeframe, "bar_timestamp": bar_timestamp,
            "payload_json": canonical, "payload_hash": digest,
            "created_at": created_at, "payload": dict(payload),
        }

    def list_decision_evidence(self, run_id: str) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            rows = db.execute(
                """SELECT * FROM strategy_backtest_decision_evidence
                   WHERE run_id=? ORDER BY bar_timestamp,symbol,timeframe""",
                (run_id,),
            ).fetchall()
        output = []
        for row in rows:
            payload = json.loads(row["payload_json"])
            if content_hash(payload) != row["payload_hash"]:
                raise BacktestRunError("backtest decision evidence hash verification failed")
            output.append({**dict(row), "payload": payload})
        return output

    def get_run(self, run_id: str) -> dict[str, Any]:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT * FROM strategy_backtest_runs WHERE run_id=?", (run_id,)
            ).fetchone()
        if row is None:
            raise BacktestRunError(f"回测运行不存在: {run_id}")
        payload = dict(row)
        payload["request"] = json.loads(payload.pop("request_json"))
        payload["result"] = json.loads(payload.pop("result_json"))
        return payload

    def list_runs(self, snapshot_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            rows = db.execute(
                """SELECT run_id,snapshot_id,suite_hash,status,account_id,report_id,
                          error_code,created_at,started_at,finished_at
                   FROM strategy_backtest_runs WHERE snapshot_id=?
                   ORDER BY created_at DESC LIMIT ?""",
                (snapshot_id, max(1, min(int(limit), 200))),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_events(self, run_id: str) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            rows = db.execute(
                """SELECT event_id,run_id,event_type,payload_json,created_at
                   FROM strategy_backtest_run_events WHERE run_id=?
                   ORDER BY created_at,event_id""", (run_id,)
            ).fetchall()
        return [{**dict(row), "payload": json.loads(row["payload_json"])}
                for row in rows]
