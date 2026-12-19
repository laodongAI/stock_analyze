"""SQLite repository for immutable strategy assets and versions."""
from __future__ import annotations

from backend.strategy_v2.application.errors import StrategyRepositoryError, StrategyNotFoundError, StrategyConflictError
from backend.strategy_v2.application.serialization import canonical_json, content_hash

from infrastructure.persistence.sqlite import (
    SQLiteDatabaseTarget,
    execute_schema_transaction,
    strategy_v2_database_path,
)
import hashlib, json, sqlite3, uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping




class SQLiteStrategyRepository:
    """Append-only strategy version store isolated from the V1 trading database."""
    def __init__(self, database_path: str | None = None, *, initialize: bool = True) -> None:
        self._database_target = SQLiteDatabaseTarget(
            strategy_v2_database_path(database_path)
        )
        self.database_path = self._database_target.database
        if not self._database_target.is_memory:
            Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        if initialize:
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
            def migrate(connection: sqlite3.Connection) -> None:
                columns = {
                    row["name"]
                    for row in connection.execute(
                        "PRAGMA table_info(strategy_versions)"
                    )
                }
                if "parent_version" not in columns:
                    connection.execute(
                        "ALTER TABLE strategy_versions ADD COLUMN parent_version INTEGER"
                    )

            execute_schema_transaction(
                db,
                """
                CREATE TABLE IF NOT EXISTS strategy_assets(
                  asset_id TEXT PRIMARY KEY,name TEXT NOT NULL,strategy_type TEXT NOT NULL,
                  description TEXT NOT NULL DEFAULT '',status TEXT NOT NULL DEFAULT 'active',
                  created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS strategy_versions(
                  asset_id TEXT NOT NULL REFERENCES strategy_assets(asset_id),
                  version INTEGER NOT NULL CHECK(version>0),parent_version INTEGER,expression_json TEXT NOT NULL,
                  metadata_json TEXT NOT NULL,dependency_json TEXT NOT NULL,
                  content_hash TEXT NOT NULL,created_at TEXT NOT NULL,
                  PRIMARY KEY(asset_id,version),UNIQUE(asset_id,content_hash));
                CREATE TRIGGER IF NOT EXISTS strategy_versions_no_update BEFORE UPDATE ON strategy_versions
                  BEGIN SELECT RAISE(ABORT,'strategy versions are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS strategy_versions_no_delete BEFORE DELETE ON strategy_versions
                  BEGIN SELECT RAISE(ABORT,'strategy versions are immutable'); END;
                CREATE INDEX IF NOT EXISTS idx_strategy_versions_created
                  ON strategy_versions(asset_id,created_at DESC);
                CREATE TABLE IF NOT EXISTS strategy_asset_lifecycle_events(
                  event_id TEXT PRIMARY KEY, asset_id TEXT NOT NULL REFERENCES strategy_assets(asset_id),
                  from_status TEXT NOT NULL, to_status TEXT NOT NULL, reason TEXT NOT NULL,
                  created_at TEXT NOT NULL);
                CREATE TRIGGER IF NOT EXISTS strategy_asset_lifecycle_no_update
                  BEFORE UPDATE ON strategy_asset_lifecycle_events
                  BEGIN SELECT RAISE(ABORT,'strategy asset lifecycle events are append-only'); END;
                CREATE TRIGGER IF NOT EXISTS strategy_asset_lifecycle_no_delete
                  BEFORE DELETE ON strategy_asset_lifecycle_events
                  BEGIN SELECT RAISE(ABORT,'strategy asset lifecycle events are append-only'); END;
                CREATE TABLE IF NOT EXISTS strategy_node_lifecycle(
                  node_id TEXT NOT NULL, version INTEGER NOT NULL CHECK(version>0),
                  status TEXT NOT NULL CHECK(status IN ('published','deprecated')),
                  reason TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL,
                  PRIMARY KEY(node_id,version));
                CREATE TABLE IF NOT EXISTS strategy_node_lifecycle_events(
                  event_id TEXT PRIMARY KEY, node_id TEXT NOT NULL, version INTEGER NOT NULL,
                  from_status TEXT NOT NULL, to_status TEXT NOT NULL, reason TEXT NOT NULL,
                  created_at TEXT NOT NULL);
                CREATE TRIGGER IF NOT EXISTS strategy_node_lifecycle_events_no_update
                  BEFORE UPDATE ON strategy_node_lifecycle_events
                  BEGIN SELECT RAISE(ABORT,'strategy node lifecycle events are append-only'); END;
                CREATE TRIGGER IF NOT EXISTS strategy_node_lifecycle_events_no_delete
                  BEFORE DELETE ON strategy_node_lifecycle_events
                  BEGIN SELECT RAISE(ABORT,'strategy node lifecycle events are append-only'); END;
                CREATE TABLE IF NOT EXISTS strategy_elements(element_id TEXT PRIMARY KEY,name TEXT NOT NULL,description TEXT NOT NULL DEFAULT '',status TEXT NOT NULL DEFAULT 'active',created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS strategy_element_versions(element_id TEXT NOT NULL REFERENCES strategy_elements(element_id),version INTEGER NOT NULL CHECK(version>0),parent_version INTEGER,expression_json TEXT NOT NULL,metadata_json TEXT NOT NULL,dependency_json TEXT NOT NULL,content_hash TEXT NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(element_id,version),UNIQUE(element_id,content_hash));
                CREATE TRIGGER IF NOT EXISTS strategy_element_versions_no_update BEFORE UPDATE ON strategy_element_versions BEGIN SELECT RAISE(ABORT,'strategy element versions are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS strategy_element_versions_no_delete BEFORE DELETE ON strategy_element_versions BEGIN SELECT RAISE(ABORT,'strategy element versions are immutable'); END;
                CREATE TABLE IF NOT EXISTS strategy_data_imports(
                  import_id TEXT PRIMARY KEY,
                  file_sha256 TEXT NOT NULL UNIQUE,
                  source_path TEXT NOT NULL,
                  report_json TEXT NOT NULL,
                  imported_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS strategy_asset_import_identities(
                  namespace TEXT NOT NULL,
                  strategy_id TEXT NOT NULL,
                  asset_id TEXT NOT NULL UNIQUE REFERENCES strategy_assets(asset_id),
                  created_at TEXT NOT NULL,
                  PRIMARY KEY(namespace,strategy_id)
                );
                CREATE TRIGGER IF NOT EXISTS strategy_data_imports_no_update
                  BEFORE UPDATE ON strategy_data_imports
                  BEGIN SELECT RAISE(ABORT,'strategy data import records are append-only'); END;
                CREATE TRIGGER IF NOT EXISTS strategy_data_imports_no_delete
                  BEFORE DELETE ON strategy_data_imports
                  BEGIN SELECT RAISE(ABORT,'strategy data import records are append-only'); END;
                CREATE TABLE IF NOT EXISTS strategy_element_lifecycle_events(event_id TEXT PRIMARY KEY,element_id TEXT NOT NULL REFERENCES strategy_elements(element_id),from_status TEXT NOT NULL,to_status TEXT NOT NULL,reason TEXT NOT NULL,created_at TEXT NOT NULL);
                CREATE TRIGGER IF NOT EXISTS strategy_element_lifecycle_events_no_update BEFORE UPDATE ON strategy_element_lifecycle_events BEGIN SELECT RAISE(ABORT,'strategy element lifecycle events are append-only'); END;
                CREATE TRIGGER IF NOT EXISTS strategy_element_lifecycle_events_no_delete BEFORE DELETE ON strategy_element_lifecycle_events BEGIN SELECT RAISE(ABORT,'strategy element lifecycle events are append-only'); END;
                """,
                migration=migrate,
            )

    @staticmethod
    def _now() -> str: return datetime.now(timezone.utc).isoformat()

    def create_asset(self, *, name: str, strategy_type: str, expression: Mapping[str,Any],
                     validation: Mapping[str,Any], description: str="", metadata: Mapping[str,Any]|None=None) -> dict[str,Any]:
        if not name.strip() or strategy_type not in {"selection","buy","sell","risk"}:
            raise ValueError("策略名称不能为空，strategy_type 必须是 selection/buy/sell/risk")
        asset_id,now=str(uuid.uuid4()),self._now()
        meta=dict(metadata or {})
        deps={k:validation.get(k,[]) for k in ("node_dependencies","feature_dependencies","required_timeframes","warmup_bars","node_contracts","feature_contracts","feature_contract_manifest_hash","node_contract_manifest_hash")}
        contract = meta.get("native_contract", {})
        if isinstance(contract, Mapping):
            deps["contract_dependencies"] = {
                "required_features": list(contract.get("required_features", [])),
                "required_timeframes": list(contract.get("required_timeframes", [])),
                "required_state_fields": list(contract.get("required_state_fields", [])),
            }
        digest=content_hash({"expression":expression,"metadata":meta,"dependencies":deps})
        with closing(self._connect()) as connection, connection as db:
            db.execute("BEGIN IMMEDIATE")
            self._verify_element_dependencies(db, meta)
            db.execute("INSERT INTO strategy_assets VALUES(?,?,?,?, 'active',?,?)",
                       (asset_id,name.strip(),strategy_type,description,now,now))
            db.execute("INSERT INTO strategy_versions(asset_id,version,parent_version,expression_json,metadata_json,dependency_json,content_hash,created_at) VALUES(?,1,NULL,?,?,?,?,?)",
                       (asset_id,canonical_json(expression),canonical_json(meta),canonical_json(deps),digest,now))
            import_identity = meta.get("import_identity")
            if import_identity is not None:
                if (not isinstance(import_identity, Mapping)
                        or not isinstance(import_identity.get("namespace"), str)
                        or not import_identity["namespace"].strip()
                        or not isinstance(import_identity.get("strategy_id"), str)
                        or not import_identity["strategy_id"].strip()):
                    raise ValueError("import_identity 必须包含非空 namespace 和 strategy_id")
                db.execute(
                    "INSERT INTO strategy_asset_import_identities(namespace,strategy_id,asset_id,created_at) VALUES(?,?,?,?)",
                    (import_identity["namespace"].strip(), import_identity["strategy_id"].strip(), asset_id, now),
                )
        return self.get_version(asset_id,1)

    def create_version(self, asset_id: str, *, expression: Mapping[str,Any],
                       validation: Mapping[str,Any], metadata: Mapping[str,Any]|None=None,
                       name: str | None = None, description: str | None = None) -> dict[str,Any]:
        meta=dict(metadata or {})
        deps={k:validation.get(k,[]) for k in ("node_dependencies","feature_dependencies","required_timeframes","warmup_bars","node_contracts","feature_contracts","feature_contract_manifest_hash","node_contract_manifest_hash")}
        contract = meta.get("native_contract", {})
        if isinstance(contract, Mapping):
            deps["contract_dependencies"] = {
                "required_features": list(contract.get("required_features", [])),
                "required_timeframes": list(contract.get("required_timeframes", [])),
                "required_state_fields": list(contract.get("required_state_fields", [])),
            }
        digest=content_hash({"expression":expression,"metadata":meta,"dependencies":deps})
        with closing(self._connect()) as connection, connection as db:
            db.execute("BEGIN IMMEDIATE")
            self._verify_element_dependencies(db, meta)
            asset = db.execute("SELECT status FROM strategy_assets WHERE asset_id=?",(asset_id,)).fetchone()
            if asset is None:
                raise StrategyNotFoundError(asset_id)
            if asset["status"] != "active":
                raise StrategyConflictError("已停用或废弃的策略资产不能追加新版本")
            duplicate=db.execute("SELECT version FROM strategy_versions WHERE asset_id=? AND content_hash=?",
                                 (asset_id,digest)).fetchone()
            if duplicate: raise StrategyConflictError(f"内容未变化，已存在版本 v{duplicate['version']}")
            parent_version=db.execute("SELECT MAX(version) AS v FROM strategy_versions WHERE asset_id=?",
                                       (asset_id,)).fetchone()["v"]
            version=parent_version+1
            now=self._now()
            db.execute("""INSERT INTO strategy_versions
                (asset_id,version,parent_version,expression_json,metadata_json,dependency_json,content_hash,created_at)
                VALUES(?,?,?,?,?,?,?,?)""",
                (asset_id,version,parent_version,canonical_json(expression),canonical_json(meta),canonical_json(deps),digest,now))
            import_identity = meta.get("import_identity")
            if import_identity is not None:
                if (not isinstance(import_identity, Mapping)
                        or not isinstance(import_identity.get("namespace"), str)
                        or not import_identity["namespace"].strip()
                        or not isinstance(import_identity.get("strategy_id"), str)
                        or not import_identity["strategy_id"].strip()):
                    raise ValueError("import_identity 必须包含非空 namespace 和 strategy_id")
                db.execute(
                    "INSERT INTO strategy_asset_import_identities(namespace,strategy_id,asset_id,created_at) VALUES(?,?,?,?) "
                    "ON CONFLICT(namespace,strategy_id) DO UPDATE SET asset_id=excluded.asset_id "
                    "WHERE strategy_asset_import_identities.asset_id=excluded.asset_id",
                    (import_identity["namespace"].strip(), import_identity["strategy_id"].strip(), asset_id, now),
                )
                owner = db.execute(
                    "SELECT asset_id FROM strategy_asset_import_identities WHERE namespace=? AND strategy_id=?",
                    (import_identity["namespace"].strip(), import_identity["strategy_id"].strip()),
                ).fetchone()
                if owner is None or owner["asset_id"] != asset_id:
                    raise StrategyConflictError("策略导入身份已绑定到其他资产，拒绝覆盖")
            if name is not None or description is not None:
                db.execute(
                    "UPDATE strategy_assets SET name=COALESCE(?,name),description=COALESCE(?,description),updated_at=? WHERE asset_id=?",
                    (name.strip() if isinstance(name, str) and name.strip() else None,
                     description, now, asset_id),
                )
            else:
                db.execute("UPDATE strategy_assets SET updated_at=? WHERE asset_id=?", (now, asset_id))
        return self.get_version(asset_id,version)

    def list_assets(self, *, strategy_type: str | None = None, limit: int = 100, offset: int = 0) -> list[dict[str,Any]]:
        if not 1 <= limit <= 500 or offset < 0:
            raise ValueError("limit 必须为 1..500，offset 不能小于 0")
        with closing(self._connect()) as connection, connection as db:
            if strategy_type is None:
                rows=db.execute("""SELECT a.*,MAX(v.version) AS latest_version
                    FROM strategy_assets a LEFT JOIN strategy_versions v ON v.asset_id=a.asset_id
                    GROUP BY a.asset_id ORDER BY a.updated_at DESC LIMIT ? OFFSET ?""",
                    (limit,offset)).fetchall()
            else:
                rows=db.execute("""SELECT a.*,MAX(v.version) AS latest_version
                    FROM strategy_assets a LEFT JOIN strategy_versions v ON v.asset_id=a.asset_id
                    WHERE a.strategy_type=? GROUP BY a.asset_id
                    ORDER BY a.updated_at DESC LIMIT ? OFFSET ?""",
                    (strategy_type,limit,offset)).fetchall()
        return [dict(row) for row in rows]

    def get_asset(self, asset_id: str) -> dict[str,Any]:
        with closing(self._connect()) as connection, connection as db:
            row=db.execute("SELECT * FROM strategy_assets WHERE asset_id=?",(asset_id,)).fetchone()
            if row is None: raise StrategyNotFoundError(asset_id)
            latest=db.execute("SELECT MAX(version) AS v FROM strategy_versions WHERE asset_id=?",(asset_id,)).fetchone()["v"]
        return {**dict(row),"latest_version":latest}


    def list_node_lifecycle(self) -> dict[tuple[str, int], str]:
        with closing(self._connect()) as connection, connection as db:
            rows = db.execute("SELECT node_id,version,status FROM strategy_node_lifecycle").fetchall()
        return {(row["node_id"], int(row["version"])): row["status"] for row in rows}

    def set_node_status(self, node_id: str, version: int, status: str, reason: str = "") -> dict[str, Any]:
        if not node_id.strip() or version < 1 or status not in {"published", "deprecated"}:
            raise ValueError("节点标识、正整数版本或 published/deprecated 状态无效")
        now = self._now()
        with closing(self._connect()) as connection, connection as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM strategy_node_lifecycle WHERE node_id=? AND version=?",
                             (node_id, version)).fetchone()
            previous = row["status"] if row else "published"
            if previous != status:
                db.execute("INSERT INTO strategy_node_lifecycle_events VALUES(?,?,?,?,?,?,?)",
                           (str(uuid.uuid4()), node_id, version, previous, status, reason.strip(), now))
            db.execute("""INSERT INTO strategy_node_lifecycle(node_id,version,status,reason,updated_at)
                VALUES(?,?,?,?,?) ON CONFLICT(node_id,version) DO UPDATE SET
                status=excluded.status,reason=excluded.reason,updated_at=excluded.updated_at""",
                (node_id, version, status, reason.strip(), now))
            db.execute("COMMIT")
        return {"node_id": node_id, "version": version, "status": status, "reason": reason.strip()}

    def set_asset_status(self, asset_id: str, status: str, reason: str = "") -> dict[str, Any]:
        if status not in {"active", "deprecated", "archived"}:
            raise ValueError("资产状态必须是 active/deprecated/archived")
        now = self._now()
        with closing(self._connect()) as connection, connection as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM strategy_assets WHERE asset_id=?", (asset_id,)).fetchone()
            if row is None:
                raise StrategyNotFoundError(asset_id)
            if row["status"] != status:
                db.execute("INSERT INTO strategy_asset_lifecycle_events VALUES(?,?,?,?,?,?)",
                           (str(uuid.uuid4()), asset_id, row["status"], status, reason.strip(), now))
            db.execute("UPDATE strategy_assets SET status=?,updated_at=? WHERE asset_id=?",
                       (status, now, asset_id))
            db.execute("COMMIT")
        return {**self.get_asset(asset_id), "lifecycle_reason": reason.strip()}

    def get_version(self, asset_id: str, version: int) -> dict[str,Any]:
        with closing(self._connect()) as connection, connection as db:
            row=db.execute("SELECT * FROM strategy_versions WHERE asset_id=? AND version=?",(asset_id,version)).fetchone()
        if row is None: raise StrategyNotFoundError(f"{asset_id}@v{version}")
        return self._decode(row)

    def list_versions(self, asset_id: str) -> list[dict[str,Any]]:
        self.get_asset(asset_id)
        with closing(self._connect()) as connection, connection as db:
            rows=db.execute("SELECT * FROM strategy_versions WHERE asset_id=? ORDER BY version DESC",(asset_id,)).fetchall()
        return [self._decode(row) for row in rows]

    def list_elements(self, *, status: str | None = None, q: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT e.*, MAX(v.version) AS latest_version FROM strategy_elements e LEFT JOIN strategy_element_versions v ON v.element_id=e.element_id"
        args: list[Any] = []; where = []
        if status: where.append("e.status=?"); args.append(status)
        if q:
            where.append("(lower(e.name) LIKE ? OR lower(e.element_id) LIKE ? OR lower(e.description) LIKE ?)")
            needle = f"%{q.casefold()}%"; args.extend([needle, needle, needle])
        if where: sql += " WHERE " + " AND ".join(where)
        sql += " GROUP BY e.element_id ORDER BY e.updated_at DESC"
        with closing(self._connect()) as connection, connection as db: rows = db.execute(sql, args).fetchall()
        return [dict(row) for row in rows]

    def get_element(self, element_id: str) -> dict[str, Any]:
        with closing(self._connect()) as connection, connection as db:
            row = db.execute("SELECT e.*, MAX(v.version) AS latest_version FROM strategy_elements e LEFT JOIN strategy_element_versions v ON v.element_id=e.element_id WHERE e.element_id=? GROUP BY e.element_id", (element_id,)).fetchone()
        if row is None: raise StrategyNotFoundError(element_id)
        return dict(row)

    def get_element_version(self, element_id: str, version: int) -> dict[str, Any]:
        with closing(self._connect()) as connection, connection as db:
            row = db.execute("SELECT * FROM strategy_element_versions WHERE element_id=? AND version=?", (element_id, version)).fetchone()
        if row is None: raise StrategyNotFoundError(f"{element_id}@v{version}")
        return {"element_id": row["element_id"], "version": row["version"], "parent_version": row["parent_version"], "expression": json.loads(row["expression_json"]), "metadata": json.loads(row["metadata_json"]), "dependencies": json.loads(row["dependency_json"]), "content_hash": row["content_hash"], "created_at": row["created_at"]}

    @staticmethod
    def _verify_element_dependencies(db: sqlite3.Connection, metadata: Mapping[str, Any]) -> None:
        dependencies = metadata.get("element_dependencies", [])
        if not isinstance(dependencies, list):
            raise ValueError("element_dependencies 必须是数组")
        for item in dependencies:
            if not isinstance(item, Mapping):
                raise ValueError("基础元素依赖记录必须是对象")
            element_id, version, expected_hash = item.get("element_id"), item.get("version"), item.get("content_hash")
            if not isinstance(element_id, str) or not element_id or not isinstance(version, int) or isinstance(version, bool) or version < 1:
                raise ValueError("基础元素依赖缺少有效 element_id/version")
            row = db.execute("""SELECT e.status,v.content_hash FROM strategy_elements e
                JOIN strategy_element_versions v ON v.element_id=e.element_id
                WHERE e.element_id=? AND v.version=?""", (element_id, version)).fetchone()
            if row is None or row["status"] != "active" or row["content_hash"] != expected_hash:
                raise StrategyConflictError(f"基础元素依赖已变化或不可用: {element_id}@v{version}")

    def create_element(self, *, name: str, description: str, expression: Mapping[str, Any], validation: Mapping[str, Any], metadata: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if not name.strip(): raise ValueError("基础元素名称不能为空")
        element_id, now = str(uuid.uuid4()), self._now(); meta = dict(metadata or {})
        deps = {key: validation.get(key, []) for key in ("node_dependencies", "feature_dependencies", "required_timeframes", "warmup_bars", "node_contracts", "feature_contracts", "feature_contract_manifest_hash", "node_contract_manifest_hash")}
        digest = content_hash({"expression": expression, "metadata": meta, "dependencies": deps})
        with closing(self._connect()) as connection, connection as db:
            db.execute("BEGIN IMMEDIATE")
            self._verify_element_dependencies(db, meta)
            db.execute("INSERT INTO strategy_elements VALUES(?,?,?,'active',?,?)", (element_id, name.strip(), description.strip(), now, now))
            db.execute("INSERT INTO strategy_element_versions (element_id,version,parent_version,expression_json,metadata_json,dependency_json,content_hash,created_at) VALUES(?,1,NULL,?,?,?,?,?)", (element_id, canonical_json(expression), canonical_json(meta), canonical_json(deps), digest, now))
        return self.get_element_version(element_id, 1)

    def create_element_version(self, element_id: str, *, expression: Mapping[str, Any], validation: Mapping[str, Any], metadata: Mapping[str, Any] | None = None) -> dict[str, Any]:
        meta = dict(metadata or {}); deps = {key: validation.get(key, []) for key in ("node_dependencies", "feature_dependencies", "required_timeframes", "warmup_bars", "node_contracts", "feature_contracts", "feature_contract_manifest_hash", "node_contract_manifest_hash")}
        digest = content_hash({"expression": expression, "metadata": meta, "dependencies": deps})
        with closing(self._connect()) as connection, connection as db:
            db.execute("BEGIN IMMEDIATE"); self._verify_element_dependencies(db, meta)
            row = db.execute("SELECT status FROM strategy_elements WHERE element_id=?", (element_id,)).fetchone()
            if row is None: raise StrategyNotFoundError(element_id)
            if row["status"] != "active": raise StrategyConflictError("已废弃或归档的基础元素不能追加新版本")
            duplicate = db.execute("SELECT version FROM strategy_element_versions WHERE element_id=? AND content_hash=?", (element_id, digest)).fetchone()
            if duplicate: raise StrategyConflictError(f"基础元素内容未变化，已存在版本 v{duplicate['version']}")
            parent = db.execute("SELECT MAX(version) AS v FROM strategy_element_versions WHERE element_id=?", (element_id,)).fetchone()["v"]
            version, now = int(parent or 0) + 1, self._now()
            db.execute("INSERT INTO strategy_element_versions (element_id,version,parent_version,expression_json,metadata_json,dependency_json,content_hash,created_at) VALUES(?,?,?,?,?,?,?,?)", (element_id, version, parent, canonical_json(expression), canonical_json(meta), canonical_json(deps), digest, now))
            db.execute("UPDATE strategy_elements SET updated_at=? WHERE element_id=?", (now, element_id))
        return self.get_element_version(element_id, version)

    def list_element_versions(self, element_id: str) -> list[dict[str, Any]]:
        self.get_element(element_id)
        with closing(self._connect()) as connection, connection as db: rows = db.execute("SELECT version FROM strategy_element_versions WHERE element_id=? ORDER BY version DESC", (element_id,)).fetchall()
        return [self.get_element_version(element_id, int(row["version"])) for row in rows]

    def set_element_status(self, element_id: str, status: str, reason: str = "") -> dict[str, Any]:
        if status not in {"active", "deprecated", "archived"}: raise ValueError("基础元素状态必须是 active/deprecated/archived")
        now = self._now()
        with closing(self._connect()) as connection, connection as db:
            db.execute("BEGIN IMMEDIATE"); row = db.execute("SELECT status FROM strategy_elements WHERE element_id=?", (element_id,)).fetchone()
            if row is None: raise StrategyNotFoundError(element_id)
            if row["status"] != status: db.execute("INSERT INTO strategy_element_lifecycle_events VALUES(?,?,?,?,?,?)", (str(uuid.uuid4()), element_id, row["status"], status, reason.strip(), now))
            db.execute("UPDATE strategy_elements SET status=?,updated_at=? WHERE element_id=?", (status, now, element_id)); db.execute("COMMIT")
        return {**self.get_element(element_id), "lifecycle_reason": reason.strip()}

    def find_asset_by_import_identity(self, namespace: str, strategy_id: str) -> dict[str, Any] | None:
        """Find a stable imported asset identity, including pre-index legacy imports."""
        with closing(self._connect()) as connection, connection as db:
            assets_table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='strategy_assets'"
            ).fetchone()
            if assets_table is None:
                return None
            table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='strategy_asset_import_identities'"
            ).fetchone()
            if table is not None:
                row = db.execute(
                    "SELECT asset_id FROM strategy_asset_import_identities WHERE namespace=? AND strategy_id=?",
                    (namespace, strategy_id),
                ).fetchone()
                if row is not None:
                    return self.get_asset(str(row["asset_id"]))
            # Compatibility path for assets imported before the unique identity index existed.
            rows = db.execute(
                """SELECT a.asset_id,v.metadata_json FROM strategy_assets a
                   JOIN strategy_versions v ON v.asset_id=a.asset_id
                   WHERE v.version=(SELECT MAX(v2.version) FROM strategy_versions v2 WHERE v2.asset_id=a.asset_id)
                   ORDER BY a.created_at,a.asset_id"""
            ).fetchall()
            for row in rows:
                metadata = json.loads(row["metadata_json"])
                if metadata.get("import_identity") == {"namespace": namespace, "strategy_id": strategy_id}:
                    return self.get_asset(str(row["asset_id"]))
        return None

    def strategy_import_snapshot(self, namespace: str) -> dict[str, Any]:
        """Return a deterministic before/after inventory for one import namespace."""
        with closing(self._connect()) as connection, connection as db:
            tables = {
                str(row["name"]) for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('strategy_assets','strategy_versions')"
                )
            }
            if tables != {"strategy_assets", "strategy_versions"}:
                empty = canonical_json([])
                return {
                    "asset_count": 0, "version_count": 0,
                    "content_sha256": hashlib.sha256(empty.encode("utf-8")).hexdigest(),
                }
            rows = db.execute(
                """SELECT a.asset_id,a.name,a.strategy_type,a.description,
                          v.version,v.content_hash,v.metadata_json
                   FROM strategy_assets a JOIN strategy_versions v ON v.asset_id=a.asset_id
                   WHERE v.version=(SELECT MAX(v2.version) FROM strategy_versions v2 WHERE v2.asset_id=a.asset_id)
                   ORDER BY a.asset_id"""
            ).fetchall()
            selected = []
            for row in rows:
                metadata = json.loads(row["metadata_json"])
                identity = metadata.get("import_identity", {})
                if isinstance(identity, Mapping) and identity.get("namespace") == namespace:
                    versions = db.execute(
                        "SELECT version,content_hash FROM strategy_versions WHERE asset_id=? ORDER BY version",
                        (row["asset_id"],),
                    ).fetchall()
                    selected.append({
                        "asset_id": row["asset_id"], "name": row["name"],
                        "strategy_type": row["strategy_type"], "description": row["description"],
                        "latest_version": int(row["version"]),
                        "versions": [{"version": int(v["version"]), "content_hash": v["content_hash"]} for v in versions],
                    })
        encoded = canonical_json(selected)
        return {
            "asset_count": len(selected),
            "version_count": sum(len(item["versions"]) for item in selected),
            "content_sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
        }

    def get_strategy_data_import(self, file_sha256: str) -> dict[str, Any] | None:
        with closing(self._connect()) as connection, connection as db:
            table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='strategy_data_imports'"
            ).fetchone()
            if table is None:
                return None
            row = db.execute(
                "SELECT * FROM strategy_data_imports WHERE file_sha256=?",
                (file_sha256,),
            ).fetchone()
        if row is None:
            return None
        return {
            "import_id": row["import_id"], "file_sha256": row["file_sha256"],
            "source_path": row["source_path"], "report": json.loads(row["report_json"]),
            "imported_at": row["imported_at"],
        }

    def record_strategy_data_import(
        self, *, file_sha256: str, source_path: str, report: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Append an immutable import receipt; repeated hashes return the first receipt."""
        if len(file_sha256) != 64 or any(ch not in "0123456789abcdef" for ch in file_sha256):
            raise ValueError("file_sha256 必须是小写 SHA-256 十六进制摘要")
        now = self._now()
        with closing(self._connect()) as connection, connection as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT import_id FROM strategy_data_imports WHERE file_sha256=?",
                (file_sha256,),
            ).fetchone()
            if existing is None:
                import_id = str(uuid.uuid4())
                db.execute(
                    "INSERT INTO strategy_data_imports(import_id,file_sha256,source_path,report_json,imported_at) VALUES(?,?,?,?,?)",
                    (import_id, file_sha256, source_path, canonical_json(dict(report)), now),
                )
            else:
                import_id = str(existing["import_id"])
            db.execute("COMMIT")
        return self.get_strategy_data_import(file_sha256) or {"import_id": import_id}

    @staticmethod
    def _decode(row: sqlite3.Row) -> dict[str,Any]:
        return {"asset_id":row["asset_id"],"version":row["version"],"parent_version":row["parent_version"],
                "expression":json.loads(row["expression_json"]),"metadata":json.loads(row["metadata_json"]),
                "dependencies":json.loads(row["dependency_json"]),"content_hash":row["content_hash"],
                "created_at":row["created_at"]}
