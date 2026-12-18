"""SQLite persistence adapters for V1-to-V2 migration evidence.

These repositories own schema creation, immutable archive writes and migration
manifest persistence. Application migration workflows depend on these adapters
through explicit repository interfaces; this module does not import application
services.
"""
from __future__ import annotations

import json
import uuid
from contextlib import closing
from typing import Any, Mapping

from infrastructure.persistence.sqlite import (
    SQLiteDatabaseTarget,
    SQLiteUnitOfWork,
    connect_sqlite,
    execute_schema_transaction,
)
from backend.strategy_v2.infrastructure.strategy_repository import canonical_json, content_hash

class V1FusionMigrationError(RuntimeError):
    pass


class MigrationManifest:
    """Append/update status ledger stored in the V2 strategy database."""

    def __init__(self, database_path: str):
        self._database_target = SQLiteDatabaseTarget(database_path)
        self.database_path = self._database_target.database
        with closing(self._database_target.connect(row_factory=None)) as db:
            execute_schema_transaction(db, """CREATE TABLE IF NOT EXISTS v1_migration_manifest(
                source_family TEXT NOT NULL,
                source_id TEXT NOT NULL,
                source_version INTEGER NOT NULL CHECK(source_version>0),
                source_digest TEXT NOT NULL,
                target_json TEXT NOT NULL,
                status TEXT NOT NULL,
                detail_json TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(source_family,source_id,source_version)
            )""")

    def get(self, family: str, source_id: str, version: int) -> dict[str, Any] | None:
        with closing(self._database_target.connect(row_factory=None)) as db:
            row = db.execute("""SELECT source_digest,target_json,status,detail_json
                FROM v1_migration_manifest
                WHERE source_family=? AND source_id=? AND source_version=?""",
                (family, source_id, version)).fetchone()
        if row is None:
            return None
        return {"source_digest": row[0], "targets": json.loads(row[1]),
                "status": row[2], "detail": json.loads(row[3])}

    def put(self, family: str, source_id: str, version: int, digest: str,
            targets: Mapping[str, Any], status: str, detail: Mapping[str, Any]) -> None:
        with SQLiteUnitOfWork(self.database_path, foreign_keys=False) as uow:
            db = uow.connection
            current = db.execute("""SELECT source_digest,target_json FROM v1_migration_manifest
                WHERE source_family=? AND source_id=? AND source_version=?""",
                (family, source_id, version)).fetchone()
            if current and current[0] != digest:
                raise V1FusionMigrationError(
                    f"source digest changed for {family}:{source_id}@v{version}; "
                    "immutable migration mapping requires manual reconciliation"
                )
            db.execute("""INSERT INTO v1_migration_manifest
                (source_family,source_id,source_version,source_digest,target_json,status,detail_json)
                VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(source_family,source_id,source_version) DO UPDATE SET
                  target_json=excluded.target_json,status=excluded.status,
                  detail_json=excluded.detail_json,updated_at=CURRENT_TIMESTAMP""",
                (family, source_id, version, digest,
                 json.dumps(dict(targets), ensure_ascii=False, sort_keys=True),
                 status, json.dumps(dict(detail), ensure_ascii=False, sort_keys=True)))



class HistoricalMigrationError(RuntimeError):
    pass


class HistoricalArchiveRepository:
    """Append-only raw history archive plus explicit version and ledger edges."""

    def __init__(self, database_path: str):
        self._database_target = SQLiteDatabaseTarget(database_path)
        self.database_path = self._database_target.database
        with closing(self._database_target.connect(row_factory=None)) as db:
            def migrate(connection) -> None:
                columns = {
                    str(row[1])
                    for row in connection.execute(
                        "PRAGMA table_info(v1_history_links)"
                    )
                }
                if "source_family" not in columns:
                    connection.execute(
                        "ALTER TABLE v1_history_links ADD COLUMN source_family TEXT"
                    )
                if "source_digest" not in columns:
                    connection.execute(
                        "ALTER TABLE v1_history_links ADD COLUMN source_digest TEXT"
                    )

            execute_schema_transaction(
                db,
                """
                CREATE TABLE IF NOT EXISTS v1_history_records(
                    source_table TEXT NOT NULL,
                    source_key TEXT NOT NULL,
                    source_digest TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(source_table,source_key)
                );
                CREATE TABLE IF NOT EXISTS v1_history_links(
                    source_table TEXT NOT NULL,
                    source_key TEXT NOT NULL,
                    link_role TEXT NOT NULL,
                    source_strategy_id TEXT,
                    source_version INTEGER,
                    source_family TEXT,
                    source_digest TEXT,
                    target_suite_id TEXT,
                    target_suite_version INTEGER,
                    target_assets_json TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY(source_table,source_key,link_role)
                );
                CREATE TABLE IF NOT EXISTS v1_history_edges(
                    source_table TEXT NOT NULL,
                    source_key TEXT NOT NULL,
                    target_table TEXT NOT NULL,
                    target_key TEXT NOT NULL,
                    relation_type TEXT NOT NULL,
                    PRIMARY KEY(source_table,source_key,target_table,target_key,relation_type)
                );
                CREATE TRIGGER IF NOT EXISTS v1_history_records_no_update
                    BEFORE UPDATE ON v1_history_records
                    BEGIN SELECT RAISE(ABORT,'V1 history archive is immutable'); END;
                CREATE TRIGGER IF NOT EXISTS v1_history_records_no_delete
                    BEFORE DELETE ON v1_history_records
                    BEGIN SELECT RAISE(ABORT,'V1 history archive is immutable'); END;
                CREATE TRIGGER IF NOT EXISTS v1_history_links_no_update
                    BEFORE UPDATE ON v1_history_links
                    BEGIN SELECT RAISE(ABORT,'V1 history links are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS v1_history_links_no_delete
                    BEFORE DELETE ON v1_history_links
                    BEGIN SELECT RAISE(ABORT,'V1 history links are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS v1_history_edges_no_update
                    BEFORE UPDATE ON v1_history_edges
                    BEGIN SELECT RAISE(ABORT,'V1 history edges are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS v1_history_edges_no_delete
                    BEFORE DELETE ON v1_history_edges
                    BEGIN SELECT RAISE(ABORT,'V1 history edges are immutable'); END;
                """,
                migration=migrate,
            )

    def put_record(self, table: str, key: str, payload: dict[str, Any], digest: str) -> None:
        with SQLiteUnitOfWork(self.database_path, foreign_keys=False) as uow:
            db = uow.connection
            current = db.execute(
                "SELECT source_digest,payload_json FROM v1_history_records WHERE source_table=? AND source_key=?",
                (table, key),
            ).fetchone()
            payload_json = canonical_json(payload)
            if current and (current[0] != digest or current[1] != payload_json):
                raise HistoricalMigrationError(f"immutable history conflict: {table}:{key}")
            if current is None:
                db.execute(
                    "INSERT INTO v1_history_records("
                    "source_table,source_key,source_digest,payload_json"
                    ") VALUES(?,?,?,?)",
                    (table, key, digest, payload_json),
                )


    def put_link(self, table: str, key: str, role: str, strategy_id: str | None,
                 version: int | None, targets: dict[str, Any] | None,
                 status: str, reason: str = "", source_family: str | None = None,
                 source_digest: str | None = None) -> None:
        targets = targets or {}
        values = (
            table, key, role, strategy_id, version, source_family, source_digest,
            targets.get("suite_id"), targets.get("suite_version"),
            canonical_json(targets.get("assets", {})), status, reason,
        )
        with SQLiteUnitOfWork(self.database_path, foreign_keys=False) as uow:
            db = uow.connection
            current = db.execute("""SELECT source_strategy_id,source_version,source_family,source_digest,
                target_suite_id,target_suite_version,target_assets_json,status,reason
                FROM v1_history_links WHERE source_table=? AND source_key=? AND link_role=?""",
                (table, key, role)).fetchone()
            expected = values[3:]
            if current and tuple(current) != expected:
                raise HistoricalMigrationError(f"immutable history link conflict: {table}:{key}:{role}")
            if current is None:
                db.execute("""INSERT INTO v1_history_links(
                    source_table,source_key,link_role,source_strategy_id,source_version,
                    source_family,source_digest,target_suite_id,target_suite_version,
                    target_assets_json,status,reason
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", values)


    def put_edge(self, source_table: str, source_key: str, target_table: str,
                 target_key: str, relation_type: str) -> None:
        with SQLiteUnitOfWork(self.database_path, foreign_keys=False) as uow:
            db = uow.connection
            db.execute("""INSERT OR IGNORE INTO v1_history_edges(
                source_table,source_key,target_table,target_key,relation_type
            ) VALUES(?,?,?,?,?)""",
            (source_table, source_key, target_table, target_key, relation_type))



class StrategyLabMigrationError(RuntimeError):
    pass


class ResearchDefinitionRepository:
    """Append-only catalog for V1 research definitions; never an executable strategy asset."""

    def __init__(self, database_path: str):
        self._database_target = SQLiteDatabaseTarget(database_path)
        self.database_path = self._database_target.database
        with closing(self._database_target.connect(row_factory=None)) as db:
            execute_schema_transaction(db, """
                CREATE TABLE IF NOT EXISTS v1_research_definitions(
                    research_id TEXT PRIMARY KEY,
                    source_family TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    source_version INTEGER NOT NULL CHECK(source_version>0),
                    source_digest TEXT NOT NULL,
                    research_kind TEXT NOT NULL CHECK(research_kind IN ('trade','event')),
                    definition_json TEXT NOT NULL,
                    builder_id TEXT,
                    builder_sha256 TEXT,
                    execution_status TEXT NOT NULL CHECK(execution_status='research_only'),
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(source_family,source_id,source_version)
                );
                CREATE TRIGGER IF NOT EXISTS v1_research_definitions_no_update
                    BEFORE UPDATE ON v1_research_definitions
                    BEGIN SELECT RAISE(ABORT,'research definitions are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS v1_research_definitions_no_delete
                    BEFORE DELETE ON v1_research_definitions
                    BEGIN SELECT RAISE(ABORT,'research definitions are immutable'); END;
            """)

    def get(self, source_id: str, version: int = 1) -> dict[str, Any] | None:
        with closing(self._database_target.connect(row_factory=None)) as db:
            row = db.execute("""SELECT research_id,source_digest,research_kind,
                definition_json,builder_id,builder_sha256,execution_status
                FROM v1_research_definitions
                WHERE source_family='strategy_lab' AND source_id=? AND source_version=?""",
                (source_id, version)).fetchone()
        if row is None:
            return None
        return {
            "research_id": row[0], "source_digest": row[1], "research_kind": row[2],
            "definition": json.loads(row[3]), "builder_id": row[4],
            "builder_sha256": row[5], "execution_status": row[6],
        }

    def put(self, record: dict[str, Any]) -> dict[str, Any]:
        with SQLiteUnitOfWork(self.database_path, foreign_keys=False) as uow:
            db = uow.connection
            current = db.execute("""SELECT research_id,source_digest,definition_json,
                builder_id,builder_sha256,research_kind FROM v1_research_definitions
                WHERE source_family='strategy_lab' AND source_id=? AND source_version=?""",
                (record["source_id"], record["source_version"])).fetchone()
            definition_json = json.dumps(record["definition"], ensure_ascii=False,
                                          sort_keys=True, separators=(",", ":"), allow_nan=False)
            if current:
                if (current[1] != record["source_digest"] or current[2] != definition_json
                        or current[3] != record["builder_id"]
                        or current[4] != record["builder_sha256"]
                        or current[5] != record["research_kind"]):
                    raise StrategyLabMigrationError(
                        f"immutable research definition conflict: {record['source_id']}@v{record['source_version']}"
                    )
                research_id = current[0]
            else:
                research_id = str(uuid.uuid4())
                db.execute("""INSERT INTO v1_research_definitions(
                    research_id,source_family,source_id,source_version,source_digest,
                    research_kind,definition_json,builder_id,builder_sha256,
                    execution_status
                ) VALUES(?,'strategy_lab',?,?,?,?,?,?,?,'research_only')""",
                    (research_id, record["source_id"], record["source_version"],
                     record["source_digest"], record["research_kind"], definition_json,
                     record["builder_id"], record["builder_sha256"]))
        return self.get(record["source_id"], record["source_version"])


def audit_native_migration_database(database_path: str) -> dict[str, Any]:
    """Read-only inventory of V2 strategy and V1 migration evidence tables."""
    from pathlib import Path

    from infrastructure.persistence.sqlite import connect_sqlite

    target: dict[str, Any] = {
        "database_path": database_path,
        "database_present": Path(database_path).exists(),
        "asset_count": 0,
        "version_count": 0,
        "by_strategy_type": {},
        "suite_count": 0,
        "suite_version_count": 0,
        "research_snapshot_count": 0,
        "research_definition_count": 0,
        "research_by_kind": {},
        "history_record_count": 0,
        "history_link_count": 0,
        "history_edge_count": 0,
        "manifest_count": 0,
        "manifest_by_family_status": {},
        "invalid_manifest_json_count": 0,
        "invalid_manifest_json": [],
        "invalid_strategy_metadata_json_count": 0,
        "invalid_strategy_metadata_json": [],
        "manifest_target_metadata_mismatch_count": 0,
        "manifest_target_metadata_mismatches": [],
        "duplicate_migration_key_count": 0,
        "duplicate_migration_keys": [],
        "history_record_digest_mismatch_count": 0,
        "history_record_digest_mismatches": [],
        "orphan_history_link_count": 0,
        "orphan_history_links": [],
        "orphan_history_edge_count": 0,
        "orphan_history_edges": [],
    }
    if not target["database_present"]:
        return target

    native_uri = Path(database_path).resolve().as_uri() + "?mode=ro"
    with closing(connect_sqlite(native_uri, uri=True, row_factory=None)) as db:
        tables = {
            str(row[0])
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }

        def count(table: str) -> int:
            if table not in tables:
                return 0
            return int(db.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])

        if "strategy_assets" in tables:
            target["asset_count"] = count("strategy_assets")
            target["version_count"] = count("strategy_versions")
            target["by_strategy_type"] = {
                str(row[0]): int(row[1])
                for row in db.execute(
                    "SELECT strategy_type,COUNT(*) FROM strategy_assets GROUP BY strategy_type"
                ).fetchall()
            }
        if "strategy_suites" in tables:
            target["suite_count"] = count("strategy_suites")
            target["suite_version_count"] = count("strategy_suite_versions")
            target["research_snapshot_count"] = count("suite_research_snapshots")
        if "v1_research_definitions" in tables:
            target["research_definition_count"] = count("v1_research_definitions")
            target["research_by_kind"] = {
                str(row[0]): int(row[1])
                for row in db.execute(
                    "SELECT research_kind,COUNT(*) FROM v1_research_definitions GROUP BY research_kind"
                ).fetchall()
            }
        for table, field in (
            ("v1_history_records", "history_record_count"),
            ("v1_history_links", "history_link_count"),
            ("v1_history_edges", "history_edge_count"),
        ):
            target[field] = count(table)
        manifest_rows = []
        manifest_targets: set[tuple[str, int]] = set()
        manifest_target_expectations: dict[tuple[str, int], list[dict[str, str]]] = {}
        if "v1_migration_manifest" in tables:
            target["manifest_count"] = count("v1_migration_manifest")
            target["manifest_by_family_status"] = {
                f"{row[0]}::{row[1]}": int(row[2])
                for row in db.execute(
                    "SELECT source_family,status,COUNT(*) "
                    "FROM v1_migration_manifest GROUP BY source_family,status"
                ).fetchall()
            }
            for row in db.execute(
                """SELECT source_family,source_id,source_version,source_digest,
                          target_json,status,detail_json
                   FROM v1_migration_manifest
                   ORDER BY source_family,source_id,source_version"""
            ).fetchall():
                identity = {
                    "source_family": str(row[0]), "source_id": str(row[1]),
                    "source_version": int(row[2]),
                }
                try:
                    targets = json.loads(row[4] or "{}")
                except (TypeError, ValueError, UnicodeDecodeError):
                    targets = {}
                    target["invalid_manifest_json"].append({
                        **identity, "field": "target_json",
                        "reason": "invalid_manifest_target_json",
                    })
                if not isinstance(targets, dict):
                    target["invalid_manifest_json"].append({
                        **identity, "field": "target_json",
                        "reason": "manifest_target_json_not_object",
                    })
                    targets = {}
                assets = targets.get("assets", {})
                alias_ref = targets.get("alias_of")
                canonical_identity = identity
                if alias_ref is not None:
                    try:
                        canonical_identity = {
                            "source_family": str(alias_ref["source_family"]),
                            "source_id": str(alias_ref["source_id"]),
                            "source_version": int(alias_ref["source_version"]),
                        }
                        if (not canonical_identity["source_family"]
                                or not canonical_identity["source_id"]
                                or canonical_identity["source_version"] <= 0):
                            raise ValueError("invalid alias identity")
                    except (KeyError, TypeError, ValueError, OverflowError):
                        target["invalid_manifest_json"].append({
                            **identity, "field": "target_json.alias_of",
                            "reason": "invalid_manifest_alias_identity",
                        })
                        canonical_identity = identity
                if not isinstance(assets, dict):
                    target["invalid_manifest_json"].append({
                        **identity, "field": "target_json.assets",
                        "reason": "manifest_assets_not_object",
                    })
                    assets = {}
                for role, ref in assets.items():
                    if not isinstance(ref, dict):
                        target["invalid_manifest_json"].append({
                            **identity, "field": f"target_json.assets.{role}",
                            "reason": "manifest_asset_reference_not_object",
                        })
                        continue
                    asset_id = str(ref.get("asset_id") or "").strip()
                    try:
                        version = int(ref.get("version"))
                    except (TypeError, ValueError, OverflowError):
                        version = 0
                    if not asset_id or version <= 0:
                        target["invalid_manifest_json"].append({
                            **identity, "field": f"target_json.assets.{role}",
                            "reason": "manifest_asset_reference_missing_identity",
                        })
                        continue
                    manifest_targets.add((asset_id, version))
                    expected_migration_key = (
                        f"{canonical_identity['source_family']}:"
                        f"{canonical_identity['source_id']}@v{canonical_identity['source_version']}:{role}"
                    )
                    manifest_target_expectations.setdefault((asset_id, version), []).append({
                        "source_family": identity["source_family"],
                        "source_id": identity["source_id"],
                        "source_version": str(identity["source_version"]),
                        "role": str(role),
                        "expected_migration_key": expected_migration_key,
                    })
                try:
                    json.loads(row[6] or "{}")
                except (TypeError, ValueError, UnicodeDecodeError):
                    target["invalid_manifest_json"].append({
                        **identity, "field": "detail_json",
                        "reason": "invalid_manifest_detail_json",
                    })
                manifest_rows.append({
                    **identity, "source_digest": str(row[3]),
                    "targets": targets, "status": str(row[5]),
                })
            target["invalid_manifest_json_count"] = len(target["invalid_manifest_json"])
        target["manifest_records"] = manifest_rows

        native_migration_versions = []
        orphan_native_versions = []
        duplicate_migration_keys: dict[str, list[dict[str, Any]]] = {}
        migration_key_index: dict[str, list[dict[str, Any]]] = {}
        asset_types = {}
        if "strategy_assets" in tables:
            asset_types = {
                str(row[0]): str(row[1])
                for row in db.execute("SELECT asset_id,strategy_type FROM strategy_assets").fetchall()
            }
        existing_strategy_versions: set[tuple[str, int]] = set()
        if "strategy_versions" in tables:
            rows = db.execute(
                """SELECT asset_id,version,metadata_json
                   FROM strategy_versions ORDER BY asset_id,version"""
            ).fetchall()
            for row in rows:
                version_key = (str(row[0]), int(row[1]))
                existing_strategy_versions.add(version_key)
                try:
                    metadata = json.loads(row[2] or "{}")
                except (TypeError, ValueError, UnicodeDecodeError):
                    metadata = {}
                    target["invalid_strategy_metadata_json"].append({
                        "asset_id": version_key[0], "version": version_key[1],
                        "field": "metadata_json",
                        "reason": "invalid_strategy_version_metadata_json",
                    })
                if not isinstance(metadata, dict):
                    target["invalid_strategy_metadata_json"].append({
                        "asset_id": version_key[0], "version": version_key[1],
                        "field": "metadata_json",
                        "reason": "strategy_version_metadata_not_object",
                    })
                    metadata = {}
                migration_key = metadata.get("migration_key")
                if not migration_key:
                    if version_key in manifest_target_expectations:
                        target["manifest_target_metadata_mismatches"].append({
                            "asset_id": version_key[0], "version": version_key[1],
                            "actual_migration_key": None,
                            "expected": manifest_target_expectations[version_key],
                            "reason": "manifest_target_missing_migration_key",
                        })
                    continue
                item = {
                    "asset_id": str(row[0]), "version": int(row[1]),
                    "migration_key": str(migration_key),
                    "migration_status": metadata.get("migration_status"),
                }
                native_migration_versions.append(item)
                migration_key_index.setdefault(str(migration_key), []).append(item)
                expectations = manifest_target_expectations.get(version_key, [])
                expected_keys = {entry["expected_migration_key"] for entry in expectations}
                if expected_keys and str(migration_key) not in expected_keys:
                    target["manifest_target_metadata_mismatches"].append({
                        **item, "expected_migration_keys": sorted(expected_keys),
                        "manifest_sources": expectations,
                        "reason": "manifest_target_migration_key_mismatch",
                    })
                roles = {entry["role"] for entry in expectations}
                if roles and (len(roles) != 1 or asset_types.get(version_key[0]) not in roles):
                    target["manifest_target_metadata_mismatches"].append({
                        **item, "expected_strategy_types": sorted(roles),
                        "actual_strategy_type": asset_types.get(version_key[0]),
                        "manifest_sources": expectations,
                        "reason": "manifest_target_strategy_type_mismatch",
                    })
                if version_key not in manifest_targets:
                    orphan_native_versions.append(item)
        duplicate_migration_keys = {
            key: values for key, values in migration_key_index.items() if len(values) > 1
        }
        target["duplicate_migration_key_count"] = len(duplicate_migration_keys)
        target["duplicate_migration_keys"] = [
            {"migration_key": key, "versions": values}
            for key, values in sorted(duplicate_migration_keys.items())
        ]
        target["manifest_target_metadata_mismatch_count"] = len(
            target["manifest_target_metadata_mismatches"]
        )
        missing_manifest_targets = [
            {"asset_id": asset_id, "version": version}
            for asset_id, version in sorted(manifest_targets - existing_strategy_versions)
        ]
        target["invalid_strategy_metadata_json_count"] = len(
            target["invalid_strategy_metadata_json"]
        )
        target["native_migration_version_count"] = len(native_migration_versions)
        target["orphan_native_migration_version_count"] = len(orphan_native_versions)
        target["orphan_native_migration_versions"] = orphan_native_versions
        target["missing_manifest_target_version_count"] = len(missing_manifest_targets)
        target["missing_manifest_target_versions"] = missing_manifest_targets

        history_links = []
        unresolved_history_links = []
        invalid_json_fields = []
        if "v1_history_links" in tables:
            for row in db.execute(
                """SELECT source_table,source_key,link_role,source_strategy_id,
                          source_version,source_family,source_digest,status,reason
                   FROM v1_history_links
                   ORDER BY source_table,source_key,link_role"""
            ).fetchall():
                item = {
                    "source_table": str(row[0]), "source_key": str(row[1]),
                    "role": str(row[2]), "strategy_id": row[3],
                    "version": row[4], "source_family": row[5],
                    "source_digest": row[6], "status": str(row[7]),
                    "reason": str(row[8] or ""),
                }
                history_links.append(item)
                if item["status"] == "unresolved_source_version":
                    unresolved_history_links.append(item)
        archived_history_keys: set[tuple[str, str]] = set()
        if "v1_history_records" in tables:
            for row in db.execute(
                """SELECT source_table,source_key,source_digest,payload_json
                   FROM v1_history_records ORDER BY source_table,source_key"""
            ).fetchall():
                source_table, source_key = str(row[0]), str(row[1])
                archived_history_keys.add((source_table, source_key))
                try:
                    payload = json.loads(row[3] or "{}")
                except (TypeError, ValueError, UnicodeDecodeError):
                    invalid_json_fields.append({
                        "source_table": source_table, "source_key": source_key,
                        "field": "payload_json", "reason": "invalid_archive_payload_json",
                    })
                    continue
                if not isinstance(payload, dict):
                    invalid_json_fields.append({
                        "source_table": source_table, "source_key": source_key,
                        "field": "payload_json", "reason": "archive_payload_not_object",
                    })
                    continue
                actual_digest = content_hash(payload)
                if actual_digest != str(row[2]):
                    target["history_record_digest_mismatches"].append({
                        "source_table": source_table, "source_key": source_key,
                        "expected_digest": str(row[2]), "actual_digest": actual_digest,
                    })
                for column, raw in payload.items():
                    if not str(column).endswith("_json") or not isinstance(raw, (str, bytes)):
                        continue
                    if not raw or (isinstance(raw, str) and not raw.strip()):
                        continue
                    try:
                        json.loads(raw)
                    except (TypeError, ValueError, UnicodeDecodeError):
                        invalid_json_fields.append({
                            "source_table": source_table, "source_key": source_key,
                            "field": str(column), "reason": "invalid_embedded_json",
                        })
        orphan_history_links = [
            {**item, "reason": "history_link_source_record_missing"}
            for item in history_links
            if (item["source_table"], item["source_key"]) not in archived_history_keys
        ]
        history_edges = []
        if "v1_history_edges" in tables:
            for row in db.execute(
                """SELECT source_table,source_key,target_table,target_key,relation_type
                   FROM v1_history_edges
                   ORDER BY source_table,source_key,target_table,target_key,relation_type"""
            ).fetchall():
                history_edges.append({
                    "source_table": str(row[0]), "source_key": str(row[1]),
                    "target_table": str(row[2]), "target_key": str(row[3]),
                    "relation_type": str(row[4]),
                })
        orphan_history_edges = [
            {**item, "reason": "history_edge_endpoint_missing"}
            for item in history_edges
            if (item["source_table"], item["source_key"]) not in archived_history_keys
            or (item["target_table"], item["target_key"]) not in archived_history_keys
        ]
        target["history_link_count"] = len(history_links)
        target["history_link_details"] = history_links
        target["unresolved_history_link_count"] = len(unresolved_history_links)
        target["unresolved_history_links"] = unresolved_history_links
        target["orphan_history_link_count"] = len(orphan_history_links)
        target["orphan_history_links"] = orphan_history_links
        target["history_edge_count"] = len(history_edges)
        target["history_edge_details"] = history_edges
        target["orphan_history_edge_count"] = len(orphan_history_edges)
        target["orphan_history_edges"] = orphan_history_edges
        target["history_record_digest_mismatch_count"] = len(
            target["history_record_digest_mismatches"]
        )
        target["invalid_history_json_field_count"] = len(invalid_json_fields)
        target["invalid_history_json_fields"] = invalid_json_fields
    return target


__all__ = [
    "MigrationManifest",
    "HistoricalArchiveRepository",
    "ResearchDefinitionRepository",
    "V1FusionMigrationError",
    "HistoricalMigrationError",
    "StrategyLabMigrationError",
    "audit_native_migration_database",
]
