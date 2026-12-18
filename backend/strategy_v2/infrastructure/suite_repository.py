"""Immutable strategy suite versions, risk reports, approvals and run snapshots."""
from __future__ import annotations

from backend.strategy_v2.application.errors import SuiteRepositoryError, SuiteApprovalError


from infrastructure.persistence.sqlite import (
    SQLiteDatabaseTarget,
    execute_schema_transaction,
    strategy_v2_database_path,
)
import hashlib
import json
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .strategy_repository import (
    SQLiteStrategyRepository, canonical_json, content_hash,
    StrategyNotFoundError, StrategyConflictError,
)


REQUIRED_STRATEGY_TYPES = ("selection", "buy", "sell", "risk")


class SQLiteSuiteRepository:
    def __init__(self, database_path: str | None = None) -> None:
        self._database_target = SQLiteDatabaseTarget(
            strategy_v2_database_path(database_path)
        )
        self.database_path = self._database_target.database
        if not self._database_target.is_memory:
            Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        SQLiteStrategyRepository(self.database_path)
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
            CREATE TABLE IF NOT EXISTS strategy_suites(
              suite_id TEXT PRIMARY KEY, name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'draft',
              created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS suite_lifecycle(
              suite_id TEXT PRIMARY KEY REFERENCES strategy_suites(suite_id),
              status TEXT NOT NULL CHECK(status IN ('active','archived')),
              reason TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS strategy_suite_versions(
              suite_id TEXT NOT NULL REFERENCES strategy_suites(suite_id),
              version INTEGER NOT NULL CHECK(version>0), parent_version INTEGER,
              bindings_json TEXT NOT NULL, dependency_json TEXT NOT NULL,
              content_hash TEXT NOT NULL, created_at TEXT NOT NULL,
              PRIMARY KEY(suite_id,version), UNIQUE(suite_id,content_hash));
            CREATE TRIGGER IF NOT EXISTS suite_versions_no_update BEFORE UPDATE ON strategy_suite_versions
              BEGIN SELECT RAISE(ABORT,'suite versions are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS suite_versions_no_delete BEFORE DELETE ON strategy_suite_versions
              BEGIN SELECT RAISE(ABORT,'suite versions are immutable'); END;
            CREATE TABLE IF NOT EXISTS suite_risk_reports(
              report_id TEXT PRIMARY KEY, suite_id TEXT NOT NULL, suite_version INTEGER NOT NULL,
              report_json TEXT NOT NULL, report_hash TEXT NOT NULL, status TEXT NOT NULL,
              created_at TEXT NOT NULL,
              FOREIGN KEY(suite_id,suite_version) REFERENCES strategy_suite_versions(suite_id,version));
            CREATE TABLE IF NOT EXISTS suite_approvals(
              approval_id TEXT PRIMARY KEY, suite_id TEXT NOT NULL, suite_version INTEGER NOT NULL,
              report_id TEXT NOT NULL REFERENCES suite_risk_reports(report_id),
              report_hash TEXT NOT NULL, actor TEXT NOT NULL, status TEXT NOT NULL,
              created_at TEXT NOT NULL,
              FOREIGN KEY(suite_id,suite_version) REFERENCES strategy_suite_versions(suite_id,version));
            CREATE TABLE IF NOT EXISTS suite_snapshots(
              snapshot_id TEXT PRIMARY KEY, suite_id TEXT NOT NULL, suite_version INTEGER NOT NULL,
              approval_id TEXT NOT NULL REFERENCES suite_approvals(approval_id),
              snapshot_json TEXT NOT NULL, snapshot_hash TEXT NOT NULL, created_at TEXT NOT NULL,
              FOREIGN KEY(suite_id,suite_version) REFERENCES strategy_suite_versions(suite_id,version));
            CREATE TRIGGER IF NOT EXISTS suite_risk_reports_no_update BEFORE UPDATE ON suite_risk_reports
              BEGIN SELECT RAISE(ABORT,'risk reports are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS suite_risk_reports_no_delete BEFORE DELETE ON suite_risk_reports
              BEGIN SELECT RAISE(ABORT,'risk reports are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS suite_approvals_no_update BEFORE UPDATE ON suite_approvals
              BEGIN SELECT RAISE(ABORT,'suite approvals are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS suite_approvals_no_delete BEFORE DELETE ON suite_approvals
              BEGIN SELECT RAISE(ABORT,'suite approvals are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS suite_snapshots_no_update BEFORE UPDATE ON suite_snapshots
              BEGIN SELECT RAISE(ABORT,'suite snapshots are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS suite_snapshots_no_delete BEFORE DELETE ON suite_snapshots
              BEGIN SELECT RAISE(ABORT,'suite snapshots are immutable'); END;
            CREATE TABLE IF NOT EXISTS suite_research_snapshots(
              snapshot_id TEXT PRIMARY KEY, suite_id TEXT NOT NULL, suite_version INTEGER NOT NULL,
              snapshot_json TEXT NOT NULL, snapshot_hash TEXT NOT NULL, created_at TEXT NOT NULL,
              FOREIGN KEY(suite_id,suite_version) REFERENCES strategy_suite_versions(suite_id,version));
            CREATE TRIGGER IF NOT EXISTS suite_research_snapshots_no_update BEFORE UPDATE ON suite_research_snapshots
              BEGIN SELECT RAISE(ABORT,'research snapshots are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS suite_research_snapshots_no_delete BEFORE DELETE ON suite_research_snapshots
              BEGIN SELECT RAISE(ABORT,'research snapshots are immutable'); END;
            CREATE TABLE IF NOT EXISTS suite_audit_events(
              event_id TEXT PRIMARY KEY, suite_id TEXT NOT NULL, suite_version INTEGER,
              event_type TEXT NOT NULL, payload_json TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TRIGGER IF NOT EXISTS suite_audit_no_update BEFORE UPDATE ON suite_audit_events
              BEGIN SELECT RAISE(ABORT,'suite audit events are append-only'); END;
            CREATE TRIGGER IF NOT EXISTS suite_audit_no_delete BEFORE DELETE ON suite_audit_events
              BEGIN SELECT RAISE(ABORT,'suite audit events are append-only'); END;
            """)

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def _verify_bindings(self, db: sqlite3.Connection, bindings: Mapping[str, Any]) -> dict[str, Any]:
        if set(bindings) != set(REQUIRED_STRATEGY_TYPES):
            raise ValueError("套装必须且只能绑定 selection/buy/sell/risk 四类策略")
        dependencies: dict[str, Any] = {}
        for strategy_type in REQUIRED_STRATEGY_TYPES:
            ref = bindings[strategy_type]
            if not isinstance(ref, Mapping):
                raise ValueError(f"{strategy_type} 绑定必须是对象")
            asset_id, version, expected_hash = ref.get("asset_id"), ref.get("version"), ref.get("content_hash")
            if not isinstance(asset_id, str) or not asset_id:
                raise ValueError(f"{strategy_type}.asset_id 必填")
            if not isinstance(version, int) or isinstance(version, bool) or version < 1:
                raise ValueError(f"{strategy_type}.version 必须是正整数")
            row = db.execute("""
                SELECT a.strategy_type, a.status, v.content_hash, v.dependency_json, v.expression_json, v.metadata_json
                FROM strategy_assets a JOIN strategy_versions v ON v.asset_id=a.asset_id
                WHERE a.asset_id=? AND v.version=?
            """, (asset_id, version)).fetchone()
            if row is None:
                raise StrategyNotFoundError(f"{asset_id}@v{version}")
            if row["strategy_type"] != strategy_type:
                raise ValueError(f"{strategy_type} 绑定了错误类型资产: {row['strategy_type']}")
            if row["status"] != "active":
                raise ValueError(f"{strategy_type} 绑定的策略已停用/废弃，不能加入新套餐")
            if not isinstance(expected_hash, str) or expected_hash != row["content_hash"]:
                raise ValueError(f"{strategy_type} 内容哈希不匹配")
            dependencies[strategy_type] = {
                "asset_id": asset_id, "version": version, "content_hash": row["content_hash"],
                "dependencies": json.loads(row["dependency_json"]),
                "expression": json.loads(row["expression_json"]),
                "metadata": json.loads(row["metadata_json"]),
            }
        return dependencies

    def create_suite(self, name: str, bindings: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("套装名称不能为空")
        now, suite_id = self._now(), str(uuid.uuid4())
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            dependencies = self._verify_bindings(db, bindings)
            digest = content_hash({"bindings": bindings, "dependencies": dependencies})
            db.execute("INSERT INTO strategy_suites VALUES(?,?,'draft',?,?)", (suite_id, name.strip(), now, now))
            db.execute("""INSERT INTO strategy_suite_versions
                (suite_id,version,parent_version,bindings_json,dependency_json,content_hash,created_at)
                VALUES(?,1,NULL,?,?,?,?)""",
                (suite_id, canonical_json(bindings), canonical_json(dependencies), digest, now))
            self._event(db, suite_id, 1, "SUITE_CREATED", {"content_hash": digest})
            db.execute("COMMIT")
        return self.get_version(suite_id, 1)

    def create_version(self, suite_id: str, bindings: Mapping[str, Any]) -> dict[str, Any]:
        now = self._now()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            suite_state = db.execute("""SELECT COALESCE(l.status,'active') AS lifecycle_status
                FROM strategy_suites s LEFT JOIN suite_lifecycle l ON l.suite_id=s.suite_id
                WHERE s.suite_id=?""", (suite_id,)).fetchone()
            if suite_state is None:
                raise SuiteRepositoryError(f"套装不存在: {suite_id}")
            if suite_state["lifecycle_status"] != "active":
                raise SuiteRepositoryError("已归档的策略套餐不能追加新版本")
            dependencies = self._verify_bindings(db, bindings)
            digest = content_hash({"bindings": bindings, "dependencies": dependencies})
            if db.execute("SELECT 1 FROM strategy_suite_versions WHERE suite_id=? AND content_hash=?",
                          (suite_id, digest)).fetchone():
                raise StrategyConflictError("套装内容未变化，拒绝创建重复版本")
            parent = db.execute("SELECT MAX(version) AS v FROM strategy_suite_versions WHERE suite_id=?",
                                (suite_id,)).fetchone()["v"]
            version = int(parent or 0) + 1
            db.execute("""INSERT INTO strategy_suite_versions
                (suite_id,version,parent_version,bindings_json,dependency_json,content_hash,created_at)
                VALUES(?,?,?,?,?,?,?)""",
                (suite_id, version, parent, canonical_json(bindings), canonical_json(dependencies), digest, now))
            db.execute("UPDATE strategy_suites SET updated_at=?,status='draft' WHERE suite_id=?", (now, suite_id))
            self._event(db, suite_id, version, "SUITE_VERSION_CREATED", {"content_hash": digest})
            db.execute("COMMIT")
        return self.get_version(suite_id, version)

    def get_version(self, suite_id: str, version: int) -> dict[str, Any]:
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM strategy_suite_versions WHERE suite_id=? AND version=?",
                             (suite_id, version)).fetchone()
        if row is None:
            raise SuiteRepositoryError(f"套装版本不存在: {suite_id}@v{version}")
        return {
            "suite_id": row["suite_id"], "version": row["version"],
            "parent_version": row["parent_version"],
            "bindings": json.loads(row["bindings_json"]),
            "dependencies": json.loads(row["dependency_json"]),
            "content_hash": row["content_hash"], "created_at": row["created_at"],
        }

    def list_suites(self, limit: int = 100) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            rows = db.execute("""
                SELECT s.*, MAX(v.version) AS latest_version,
                       COALESCE(l.status,'active') AS lifecycle_status,
                       l.reason AS lifecycle_reason
                FROM strategy_suites s
                LEFT JOIN strategy_suite_versions v ON v.suite_id=s.suite_id
                LEFT JOIN suite_lifecycle l ON l.suite_id=s.suite_id
                GROUP BY s.suite_id ORDER BY s.updated_at DESC LIMIT ?
            """, (max(1, min(limit, 500)),)).fetchall()
        return [dict(row) for row in rows]

    def set_suite_status(self, suite_id: str, status: str, reason: str = "") -> dict[str, Any]:
        if status not in {"active", "archived"}:
            raise ValueError("套餐状态必须是 active/archived")
        now = self._now()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM strategy_suites WHERE suite_id=?", (suite_id,)).fetchone() is None:
                raise SuiteRepositoryError(f"套装不存在: {suite_id}")
            db.execute("""INSERT INTO suite_lifecycle(suite_id,status,reason,updated_at)
                VALUES(?,?,?,?) ON CONFLICT(suite_id) DO UPDATE SET
                status=excluded.status,reason=excluded.reason,updated_at=excluded.updated_at""",
                (suite_id, status, reason.strip(), now))
            self._event(db, suite_id, None, "SUITE_ARCHIVED" if status == "archived" else "SUITE_REACTIVATED",
                        {"status": status, "reason": reason.strip()})
            db.execute("COMMIT")
        return next((row for row in self.list_suites() if row["suite_id"] == suite_id), {"suite_id": suite_id, "lifecycle_status": status})

    def find_suite_by_name(self, name: str) -> dict[str, Any] | None:
        """Exact-name lookup for migration recovery; unlike list_suites it is not capped."""
        with closing(self._connect()) as db:
            row = db.execute("""
                SELECT s.*, MAX(v.version) AS latest_version
                FROM strategy_suites s LEFT JOIN strategy_suite_versions v ON v.suite_id=s.suite_id
                WHERE s.name=?
                GROUP BY s.suite_id ORDER BY s.updated_at DESC LIMIT 1
            """, (name,)).fetchone()
        return dict(row) if row is not None else None

    def save_risk_report(self, suite_id: str, version: int, report: Mapping[str, Any]) -> dict[str, Any]:
        suite = self.get_version(suite_id, version)
        report_payload = {**dict(report), "suite_id": suite_id, "suite_version": version,
                          "suite_hash": suite["content_hash"]}
        digest, report_id, now = content_hash(report_payload), str(uuid.uuid4()), self._now()
        status = str(report_payload.get("status", "blocked"))
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""INSERT INTO suite_risk_reports
                (report_id,suite_id,suite_version,report_json,report_hash,status,created_at)
                VALUES(?,?,?,?,?,?,?)""",
                (report_id, suite_id, version, canonical_json(report_payload), digest, status, now))
            self._event(db, suite_id, version, "RISK_REVIEW_COMPLETED",
                        {"report_id": report_id, "report_hash": digest, "status": status})
            db.execute("COMMIT")
        return {"report_id": report_id, "report_hash": digest, **report_payload, "created_at": now}

    def approve(self, suite_id: str, version: int, report_id: str, actor: str) -> dict[str, Any]:
        if not actor.strip():
            raise ValueError("审批人不能为空")
        now, approval_id = self._now(), str(uuid.uuid4())
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            suite_row = db.execute("SELECT content_hash FROM strategy_suite_versions WHERE suite_id=? AND version=?",
                                   (suite_id, version)).fetchone()
            report = db.execute("SELECT * FROM suite_risk_reports WHERE report_id=? AND suite_id=? AND suite_version=?",
                                (report_id, suite_id, version)).fetchone()
            if suite_row is None or report is None:
                raise SuiteApprovalError("套装版本或风险报告不存在")
            if report["status"] != "passed":
                raise SuiteApprovalError("风险预审未通过，禁止审批")
            payload = json.loads(report["report_json"])
            if payload.get("suite_hash") != suite_row["content_hash"] or report["report_hash"] != content_hash(payload):
                raise SuiteApprovalError("风险报告与套装版本哈希不一致")
            checks = payload.get("checks", [])
            holdout_check = next(
                (item for item in checks if isinstance(item, Mapping) and item.get("code") == "BACKTEST_OOS_AFTER_FREEZE"),
                None,
            ) if isinstance(checks, list) else None
            if not isinstance(holdout_check, Mapping) or holdout_check.get("passed") is not True:
                raise SuiteApprovalError("缺少版本冻结后真实样本外证据，禁止生产审批")
            db.execute("""INSERT INTO suite_approvals
                (approval_id,suite_id,suite_version,report_id,report_hash,actor,status,created_at)
                VALUES(?,?,?,?,?,?, 'approved',?)""",
                (approval_id, suite_id, version, report_id, report["report_hash"], actor, now))
            db.execute("UPDATE strategy_suites SET status='approved',updated_at=? WHERE suite_id=?", (now, suite_id))
            self._event(db, suite_id, version, "SUITE_APPROVED",
                        {"approval_id": approval_id, "report_id": report_id, "actor": actor})
            db.execute("COMMIT")
        return {"approval_id": approval_id, "suite_id": suite_id, "suite_version": version,
                "report_id": report_id, "report_hash": report["report_hash"], "actor": actor,
                "status": "approved", "created_at": now}

    def create_snapshot(self, suite_id: str, version: int, approval_id: str) -> dict[str, Any]:
        suite = self.get_version(suite_id, version)
        with closing(self._connect()) as db:
            approval = db.execute("""SELECT * FROM suite_approvals
                WHERE approval_id=? AND suite_id=? AND suite_version=? AND status='approved'""",
                (approval_id, suite_id, version)).fetchone()
            if approval is None:
                raise SuiteApprovalError("没有匹配的有效审批，禁止创建运行快照")
            report = db.execute("SELECT report_json FROM suite_risk_reports WHERE report_id=?",
                                (approval["report_id"],)).fetchone()
            payload = {
                "suite_id": suite_id, "suite_version": version,
                "suite_hash": suite["content_hash"], "bindings": suite["bindings"],
                "dependencies": suite["dependencies"], "risk_report": json.loads(report["report_json"]),
                "risk_report_hash": approval["report_hash"], "approval_id": approval_id,
            }
            digest, snapshot_id, now = content_hash(payload), str(uuid.uuid4()), self._now()
            db.execute("BEGIN IMMEDIATE")
            db.execute("""INSERT INTO suite_snapshots
                (snapshot_id,suite_id,suite_version,approval_id,snapshot_json,snapshot_hash,created_at)
                VALUES(?,?,?,?,?,?,?)""",
                (snapshot_id, suite_id, version, approval_id, canonical_json(payload), digest, now))
            self._event(db, suite_id, version, "SUITE_SNAPSHOT_CREATED",
                        {"snapshot_id": snapshot_id, "snapshot_hash": digest})
            db.execute("COMMIT")
        return {"snapshot_id": snapshot_id, "snapshot_hash": digest, **payload, "created_at": now}

    def create_research_snapshot(self, suite_id: str, version: int) -> dict[str, Any]:
        """Freeze an unapproved suite version for historical research only."""
        suite = self.get_version(suite_id, version)
        payload = {
            "snapshot_type": "research",
            "suite_id": suite_id, "suite_version": version,
            "suite_hash": suite["content_hash"],
            "bindings": suite["bindings"], "dependencies": suite["dependencies"],
            "approval_id": None, "risk_report": None, "risk_report_hash": None,
        }
        digest, now = content_hash(payload), self._now()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                """SELECT snapshot_id,snapshot_hash,created_at FROM suite_research_snapshots
                   WHERE suite_id=? AND suite_version=? ORDER BY created_at,snapshot_id LIMIT 1""",
                (suite_id, version),
            ).fetchone()
            if existing is not None:
                if existing["snapshot_hash"] != digest:
                    raise SuiteRepositoryError("同一套装版本的研究快照哈希不一致，拒绝覆盖")
                db.execute("COMMIT")
                return {
                    "snapshot_id": existing["snapshot_id"],
                    "snapshot_hash": existing["snapshot_hash"],
                    **payload,
                    "created_at": existing["created_at"],
                }
            snapshot_id = str(uuid.uuid4())
            db.execute(
                """INSERT INTO suite_research_snapshots
                   (snapshot_id,suite_id,suite_version,snapshot_json,snapshot_hash,created_at)
                   VALUES(?,?,?,?,?,?)""",
                (snapshot_id, suite_id, version, canonical_json(payload), digest, now),
            )
            self._event(db, suite_id, version, "SUITE_RESEARCH_SNAPSHOT_CREATED", {
                "snapshot_id": snapshot_id, "snapshot_hash": digest,
                "purpose": "historical_backtest_only",
            })
            db.execute("COMMIT")
        return {"snapshot_id": snapshot_id, "snapshot_hash": digest, **payload, "created_at": now}

    def get_snapshot(self, snapshot_id: str) -> dict[str, Any]:
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM suite_snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
            snapshot_type = "approved"
            if row is None:
                row = db.execute(
                    "SELECT * FROM suite_research_snapshots WHERE snapshot_id=?", (snapshot_id,)
                ).fetchone()
                snapshot_type = "research"
        if row is None:
            raise SuiteRepositoryError(f"快照不存在: {snapshot_id}")
        payload = json.loads(row["snapshot_json"])
        if content_hash(payload) != row["snapshot_hash"]:
            raise SuiteRepositoryError("套装快照内容哈希校验失败")
        return {"snapshot_id": snapshot_id, "snapshot_hash": row["snapshot_hash"],
                "snapshot_type": snapshot_type, **payload, "created_at": row["created_at"]}

    def list_events(self, suite_id: str) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            rows = db.execute("SELECT * FROM suite_audit_events WHERE suite_id=? ORDER BY created_at,event_id",
                              (suite_id,)).fetchall()
        return [{"event_id": r["event_id"], "suite_id": r["suite_id"], "suite_version": r["suite_version"],
                 "event_type": r["event_type"], "payload": json.loads(r["payload_json"]),
                 "created_at": r["created_at"]} for r in rows]

    @staticmethod
    def _event(db: sqlite3.Connection, suite_id: str, version: int | None,
               event_type: str, payload: Mapping[str, Any]) -> None:
        db.execute("INSERT INTO suite_audit_events VALUES(?,?,?,?,?,?)",
                   (str(uuid.uuid4()), suite_id, version, event_type, canonical_json(payload),
                    datetime.now(timezone.utc).isoformat()))
