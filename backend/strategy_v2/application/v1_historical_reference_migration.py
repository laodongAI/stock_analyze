"""Immutable archive and reference migration for V1 strategy-set ledgers and selection snapshots."""
from __future__ import annotations

from infrastructure.persistence.sqlite import connect_sqlite

import hashlib
import json
from contextlib import closing
from typing import Any

from stock_analysis import store, strategy_set_store
from backend.strategy_v2.application.v1_fusion_migration import MigrationManifest
from backend.strategy_v2.infrastructure.strategy_repository import (
    SQLiteStrategyRepository, canonical_json, content_hash,
)


HISTORY_TABLES = (
    "rs_strategy_version", "rs_run_config", "rs_event", "rs_trade", "rs_fill",
    "rs_position", "rs_order", "rs_account", "rs_backtest", "rs_review",
    "rs_iteration", "selection_snapshot",
)


class HistoricalMigrationError(RuntimeError):
    pass


class HistoricalArchiveRepository:
    """Append-only raw history archive plus explicit version and ledger edges."""

    def __init__(self, database_path: str):
        self.database_path = database_path
        with closing(connect_sqlite(database_path, row_factory=None)) as db:
            db.executescript("""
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
            """)
            columns = {str(row[1]) for row in db.execute("PRAGMA table_info(v1_history_links)")}
            if "source_family" not in columns:
                db.execute("ALTER TABLE v1_history_links ADD COLUMN source_family TEXT")
            if "source_digest" not in columns:
                db.execute("ALTER TABLE v1_history_links ADD COLUMN source_digest TEXT")
            db.commit()

    def put_record(self, table: str, key: str, payload: dict[str, Any], digest: str) -> None:
        with closing(connect_sqlite(self.database_path, row_factory=None)) as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(
                "SELECT source_digest,payload_json FROM v1_history_records WHERE source_table=? AND source_key=?",
                (table, key),
            ).fetchone()
            payload_json = canonical_json(payload)
            if current and (current[0] != digest or current[1] != payload_json):
                raise HistoricalMigrationError(f"immutable history conflict: {table}:{key}")
            if current is None:
                db.execute(
                    "INSERT INTO v1_history_records(source_table,source_key,source_digest,payload_json) VALUES(?,?,?,?)",
                    (table, key, digest, payload_json),
                )
            db.commit()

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
        with closing(connect_sqlite(self.database_path, row_factory=None)) as db:
            db.execute("BEGIN IMMEDIATE")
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
            db.commit()

    def put_edge(self, source_table: str, source_key: str, target_table: str,
                 target_key: str, relation_type: str) -> None:
        with closing(connect_sqlite(self.database_path, row_factory=None)) as db:
            db.execute("""INSERT OR IGNORE INTO v1_history_edges(
                source_table,source_key,target_table,target_key,relation_type
            ) VALUES(?,?,?,?,?)""",
            (source_table, source_key, target_table, target_key, relation_type))
            db.commit()


def _rows(conn, table: str) -> tuple[list[str], list[dict[str, Any]], list[str]]:
    info = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    columns = [str(row[1]) for row in info]
    primary_key = [str(row[1]) for row in sorted(
        (row for row in info if int(row[5] or 0) > 0), key=lambda row: int(row[5])
    )]
    if not primary_key:
        raise HistoricalMigrationError(f"history table has no stable primary key: {table}")
    order_by = ",".join(f'"{column}"' for column in primary_key)
    cursor = conn.execute(f'SELECT * FROM "{table}" ORDER BY {order_by}')
    names = [str(item[0]) for item in cursor.description]
    records = [dict(zip(names, tuple(row), strict=True)) for row in cursor.fetchall()]
    return columns, records, primary_key


def _source_refs(table: str, record: dict[str, Any]) -> list[tuple[str, int, str]]:
    """Resolve only explicit strategy_id/version pairs, including structured JSON payloads.

    Several V1 history tables (notably rs_backtest and selection_snapshot) store
    their provenance inside JSON columns rather than top-level SQL columns. A
    profile name alone is not a strategy identity and is deliberately ignored.
    """
    refs: list[tuple[str, int, str]] = []
    strategy_id = record.get("strategy_id")
    if table == "rs_iteration":
        if strategy_id:
            for field, role in (("from_version", "iteration_from_version"),
                                ("to_version", "iteration_to_version")):
                value = record.get(field)
                if value is not None:
                    try:
                        refs.append((str(strategy_id), int(value), role))
                    except (TypeError, ValueError):
                        continue
    elif strategy_id is not None and record.get("version") is not None:
        try:
            refs.append((str(strategy_id), int(record["version"]), "strategy_version"))
        except (TypeError, ValueError):
            pass

    def visit(value: Any, path: str) -> None:
        if isinstance(value, dict):
            nested_id, nested_version = value.get("strategy_id"), value.get("version")
            if nested_id is not None and nested_version is not None:
                try:
                    ref = (str(nested_id), int(nested_version), f"payload:{path or 'root'}")
                    if ref not in refs:
                        refs.append(ref)
                except (TypeError, ValueError):
                    pass
            for key, child in value.items():
                visit(child, f"{path}.{key}" if path else str(key))
        elif isinstance(value, list):
            for index, child in enumerate(value):
                visit(child, f"{path}[{index}]")

    for column, raw in record.items():
        if not (str(column).endswith("_json") and isinstance(raw, (str, bytes))):
            continue
        try:
            decoded = json.loads(raw)
        except (TypeError, ValueError, UnicodeDecodeError):
            continue
        visit(decoded, str(column))
    return refs


def _resolve_strategy_targets(ledger: MigrationManifest, strategy_id: str,
                              version: int) -> tuple[dict[str, Any] | None, str, str | None]:
    for family in ("strategy_set_store", "strategy_set_presets",
                   "fusion_strategy_version", "paper_strategy_presets"):
        entry = ledger.get(family, strategy_id, version)
        if entry and entry["status"] in {"imported_blocked", "deduplicated_alias"}:
            return entry["targets"], family, entry["source_digest"]
    return None, "unresolved", None


def import_v1_historical_records(
    database_path: str | None = None,
    *, manifest: MigrationManifest | None = None,
) -> dict[str, Any]:
    strategies = SQLiteStrategyRepository(database_path)
    target_path = strategies.database_path
    ledger = manifest or MigrationManifest(target_path)
    archive = HistoricalArchiveRepository(target_path)

    # Ensure the legacy rs_* tables exist without changing any existing row.
    strategy_set_store.ensure_schema()
    conn = store.connect()
    table_names = {str(row[0]) for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()}
    results, table_counts = [], {}
    for table in HISTORY_TABLES:
        if table not in table_names:
            table_counts[table] = 0
            continue
        _, records, primary_key = _rows(conn, table)
        table_counts[table] = len(records)
        for record in records:
            key_payload = {column: record.get(column) for column in primary_key}
            source_key = canonical_json(key_payload)
            digest = content_hash(record)
            archive.put_record(table, source_key, record, digest)
            source_id = hashlib.sha256(f"{table}|{source_key}".encode("utf-8")).hexdigest()
            link_refs = _source_refs(table, record)
            links = []
            for strategy_id, version, role in link_refs:
                targets, source_family, source_digest = _resolve_strategy_targets(ledger, strategy_id, version)
                status = "linked" if targets else "unresolved_source_version"
                reason = "" if targets else (
                    f"No imported V1 strategy manifest for {strategy_id}@v{version}; "
                    "raw history is archived and remains queryable."
                )
                archive.put_link(table, source_key, role, strategy_id, version,
                                 targets, status, reason, source_family, source_digest)
                links.append({
                    "role": role, "strategy_id": strategy_id, "version": version,
                    "source_family": source_family, "status": status,
                })
            if not link_refs:
                archive.put_link(
                    table, source_key, "unbound_record", None, None, None,
                    "archived_unbound",
                    "Source row has no direct strategy_id/version pair; original payload is preserved.",
                )
                links.append({"role": "unbound_record", "status": "archived_unbound"})

            ledger.put(f"history:{table}", source_id, 1, digest,
                       {"source_table": table, "source_key": source_key},
                       "imported_blocked", {
                           "primary_key": key_payload,
                           "strategy_links": links,
                           "execution_gate": "historical_archive_only",
                       })
            results.append({
                "source_table": table, "source_key": source_key,
                "source_digest": digest, "primary_key": key_payload,
                "strategy_links": links,
            })

    # Preserve relational edges that are explicit in V1's ledger schema.
    by_id = {}
    for table in ("rs_trade", "rs_fill", "rs_order", "rs_position"):
        if table not in table_names:
            continue
        _, records, pks = _rows(conn, table)
        by_id[table] = {str(row.get(pks[0])): row for row in records}
    for table in ("rs_fill", "rs_order", "rs_position"):
        if table not in by_id:
            continue
        _, records, pks = _rows(conn, table)
        for record in records:
            trade_id = record.get("trade_id")
            if trade_id and str(trade_id) in by_id.get("rs_trade", {}):
                key = canonical_json({column: record.get(column) for column in pks})
                archive.put_edge(table, key, "rs_trade", canonical_json({"trade_id": str(trade_id)}),
                                 "references_trade_id")

    return {
        "source_record_count": len(results),
        "table_counts": table_counts,
        "linked_reference_count": sum(
            link["status"] == "linked"
            for row in results for link in row["strategy_links"]
        ),
        "unresolved_reference_count": sum(
            link["status"] == "unresolved_source_version"
            for row in results for link in row["strategy_links"]
        ),
        "unbound_record_count": sum(
            any(link["status"] == "archived_unbound" for link in row["strategy_links"])
            for row in results
        ),
        "results": results, "execution_enabled": False, "acceptance": False,
    }
