"""Preserve V1 Strategy Lab trade/event research definitions without inventing trade assets."""
from __future__ import annotations

from infrastructure.persistence.sqlite import connect_sqlite

import hashlib
import inspect
import json
import uuid
from contextlib import closing
from typing import Any

from stock_analysis import strategy_lab
from backend.strategy_v2.application.v1_fusion_migration import MigrationManifest
from backend.strategy_v2.application.v1_migration_audit import _research_catalog
from backend.strategy_v2.infrastructure.strategy_repository import content_hash


BUILDER_IDS = {
    "daily_vol_breakout": "_build_daily_breakout",
    "macro_regime_hold": "_build_macro_hold",
    "swing_low": "_build_swing_low",
    "t0_turn": "_build_t0_turn",
    "micro_vwap_reversion": "_build_vwap_reversion",
    "shadow_shrink": "_event_shadow",
    "market_regime": "_event_regime",
}


class StrategyLabMigrationError(RuntimeError):
    pass


class ResearchDefinitionRepository:
    """Append-only catalog for V1 research definitions; never an executable strategy asset."""

    def __init__(self, database_path: str):
        self.database_path = database_path
        with closing(connect_sqlite(database_path, row_factory=None)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS v1_research_definitions(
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
            )""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS v1_research_definitions_no_update
                BEFORE UPDATE ON v1_research_definitions
                BEGIN SELECT RAISE(ABORT,'research definitions are immutable'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS v1_research_definitions_no_delete
                BEFORE DELETE ON v1_research_definitions
                BEGIN SELECT RAISE(ABORT,'research definitions are immutable'); END""")
            db.commit()

    def get(self, source_id: str, version: int = 1) -> dict[str, Any] | None:
        with closing(connect_sqlite(self.database_path, row_factory=None)) as db:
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
        with closing(connect_sqlite(self.database_path, row_factory=None)) as db:
            db.execute("BEGIN IMMEDIATE")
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
            db.commit()
        return self.get(record["source_id"], record["source_version"])


def _builder_hash(strategy_id: str, expected_builder_id: str | None) -> str | None:
    if not expected_builder_id:
        return None
    builder = getattr(strategy_lab, expected_builder_id, None)
    if builder is None or not callable(builder):
        raise StrategyLabMigrationError(
            f"builder registry mismatch: {strategy_id} -> {expected_builder_id}"
        )
    source = inspect.getsource(builder)
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def import_strategy_lab_research_native(
    database_path: str | None = None, *, manifest: MigrationManifest | None = None,
) -> dict[str, Any]:
    from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository

    target_path = database_path or SQLiteStrategyRepository().database_path
    ledger = manifest or MigrationManifest(target_path)
    repository = ResearchDefinitionRepository(target_path)
    catalog = _research_catalog()
    results = []
    for item in catalog:
        source_id = str(item["strategy_id"])
        source_version = int(item["version"])
        digest = str(item["source_digest"])
        kind = str(item["kind"])
        if kind not in {"trade", "event"}:
            raise StrategyLabMigrationError(f"unsupported strategy_lab kind: {kind}")
        builder_id = item.get("builder_id")
        builder_hash = _builder_hash(source_id, builder_id)
        definition = {
            key: value for key, value in item.items()
            if key not in {"source_digest", "source"}
        }
        record = {
            "source_id": source_id, "source_version": source_version,
            "source_digest": digest, "research_kind": kind,
            "definition": definition, "builder_id": builder_id,
            "builder_sha256": builder_hash,
        }
        prior = ledger.get("strategy_lab", source_id, source_version)
        if prior and prior["source_digest"] != digest:
            raise StrategyLabMigrationError(f"manifest digest conflict: {source_id}@v{source_version}")
        saved = repository.put(record)
        targets = {
            "research_id": saved["research_id"],
            "research_kind": kind,
            "builder_id": builder_id,
            "builder_sha256": builder_hash,
        }
        ledger.put("strategy_lab", source_id, source_version, digest, targets,
                   "imported_blocked", {
                       "classification": "event_research_only" if kind == "event" else "trade_research_only",
                       "execution_gate": "research_only_no_strategy_asset_or_order_permission",
                       "parity": "not_proven",
                   })
        results.append({
            "strategy_id": source_id, "version": source_version,
            "research_id": saved["research_id"], "research_kind": kind,
            "builder_id": builder_id, "builder_sha256": builder_hash,
            "status": "imported_blocked", "execution_status": "research_only",
        })
    return {
        "source_count": len(catalog),
        "imported_count": len(results),
        "trade_count": sum(x["research_kind"] == "trade" for x in results),
        "event_count": sum(x["research_kind"] == "event" for x in results),
        "results": results, "execution_enabled": False,
        "parity_status": "not_proven", "acceptance": False,
    }
