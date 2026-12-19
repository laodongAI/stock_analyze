"""Immutable archive and reference migration for V1 strategy-set ledgers and selection snapshots."""
from __future__ import annotations

import hashlib
import json
from typing import Any

from backend.strategy_v2.infrastructure.v1_source_database import open_v1_source_readonly
from backend.strategy_v2.infrastructure.strategy_repository import (
    SQLiteStrategyRepository, canonical_json, content_hash,
)
from backend.strategy_v2.application.ports.migration_repositories import (
    HistoricalArchiveRepositoryPort,
    MigrationManifestPort,
)
from backend.strategy_v2.infrastructure.v1_migration_repository import (
    MigrationManifest,
    HistoricalArchiveRepository,
    HistoricalMigrationError,
)


HISTORY_TABLES = (
    "rs_strategy_version", "rs_run_config", "rs_event", "rs_trade", "rs_fill",
    "rs_position", "rs_order", "rs_account", "rs_backtest", "rs_review",
    "rs_iteration", "selection_snapshot", "strategy_definition",
    "strategy_definition_version", "strategy_lifecycle_event",
    "strategy_validation_evidence",
)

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


def _invalid_strategy_reference_fields(table: str, record: dict[str, Any]) -> list[str]:
    """Flag malformed explicit strategy/version bindings instead of archiving them as unbound."""
    invalid: list[str] = []

    def valid_version(value: Any) -> bool:
        try:
            parsed = int(value)
            return value is not None and parsed > 0 and str(parsed) == str(value).strip()
        except (TypeError, ValueError, OverflowError):
            return False

    if table == "rs_iteration":
        if record.get("strategy_id") is not None:
            for field in ("from_version", "to_version"):
                value = record.get(field)
                if value is not None and not valid_version(value):
                    invalid.append(field)
    elif record.get("strategy_id") is not None and "version" in record:
        if not valid_version(record.get("version")):
            invalid.append("version")

    def visit(value: Any, path: str) -> None:
        if isinstance(value, dict):
            # The RS definition describes its owning row. definition_version
            # versions the document format, not the strategy.
            owner = (
                table == "rs_strategy_version" and path == "definition_json"
                and "version" not in value and valid_version(value.get("definition_version"))
                and value.get("strategy_id") == record.get("strategy_id")
                and valid_version(record.get("version"))
            )
            if not owner and value.get("strategy_id") is not None and not valid_version(value.get("version")):
                invalid.append(path or "root")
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
    return invalid


def _invalid_json_fields(record: dict[str, Any]) -> list[str]:
    """Expose malformed structured history instead of silently losing its references."""
    invalid: list[str] = []
    for column, raw in record.items():
        if not (str(column).endswith("_json") and isinstance(raw, (str, bytes))):
            continue
        if not raw or (isinstance(raw, str) and not raw.strip()):
            continue
        try:
            json.loads(raw)
        except (TypeError, ValueError, UnicodeDecodeError):
            invalid.append(str(column))
    return invalid


def _resolve_strategy_targets(ledger: MigrationManifestPort, strategy_id: str,
                              version: int, source_table: str | None = None
                              ) -> tuple[dict[str, Any] | None, str, str | None]:
    if source_table in {"strategy_definition_version", "strategy_lifecycle_event",
                        "strategy_validation_evidence"}:
        entry = ledger.get("legacy_typed_strategy", strategy_id, version)
        if entry and entry["status"] in {"imported_blocked", "deduplicated_alias"}:
            return entry["targets"], "legacy_typed_strategy", entry["source_digest"]
        if entry and entry["status"] == "archived_only_blocked":
            return {"archive_only": True}, "legacy_typed_strategy", entry["source_digest"]
        return None, "legacy_typed_strategy", None
    # RS ledgers and selection snapshots are produced by the StrategySet
    # workflow. Do not fall through to a different strategy family when IDs
    # collide: a matching fusion/paper ID is not evidence of RS provenance.
    if source_table and (source_table.startswith("rs_") or source_table == "selection_snapshot"):
        candidate_families = ("strategy_set_store", "strategy_set_presets")
    else:
        candidate_families = (
            "strategy_set_store", "strategy_set_presets",
            "fusion_strategy_version", "paper_strategy_presets", "strategy_lab",
        )
    for family in candidate_families:
        entry = ledger.get(family, strategy_id, version)
        if entry and entry["status"] in {"imported_blocked", "deduplicated_alias"}:
            return entry["targets"], family, entry["source_digest"]
        if entry and entry["status"] == "archived_only_blocked":
            return {"archive_only": True}, family, entry["source_digest"]
    return None, "unresolved", None


def import_v1_historical_records(
    database_path: str | None = None,
    *,
    manifest: MigrationManifestPort | None = None,
    archive_repository: HistoricalArchiveRepositoryPort | None = None,
) -> dict[str, Any]:
    strategies = SQLiteStrategyRepository(database_path)
    target_path = strategies.database_path
    ledger = manifest or MigrationManifest(target_path)
    archive = archive_repository or HistoricalArchiveRepository(target_path)

    # The normal V1 store connection bootstraps and migrates schema. Historical
    # import is a read-only source operation, so open the existing file in mode=ro
    # and treat absent legacy tables as zero-row sources instead of creating them.
    conn = open_v1_source_readonly()
    try:
        table_names = {str(row[0]) for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()}
        source_rows = {
            table: _rows(conn, table)
            for table in HISTORY_TABLES if table in table_names
        }
    finally:
        conn.close()
    results, table_counts = [], {}
    for table in HISTORY_TABLES:
        if table not in table_names:
            table_counts[table] = 0
            continue
        _, records, primary_key = source_rows[table]
        table_counts[table] = len(records)
        for record in records:
            key_payload = {column: record.get(column) for column in primary_key}
            source_key = canonical_json(key_payload)
            digest = content_hash(record)
            archive.put_record(table, source_key, record, digest)
            source_id = hashlib.sha256(f"{table}|{source_key}".encode("utf-8")).hexdigest()
            link_refs = _source_refs(table, record)
            invalid_json_fields = _invalid_json_fields(record)
            invalid_strategy_reference_fields = _invalid_strategy_reference_fields(table, record)
            links = []
            for strategy_id, version, role in link_refs:
                targets, source_family, source_digest = _resolve_strategy_targets(ledger, strategy_id, version, table)
                status = (
                    "archived_only_linked" if targets and targets.get("archive_only") is True
                    else "linked" if targets else "unresolved_source_version"
                )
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
                "invalid_json_reference_fields": invalid_json_fields,
                "invalid_strategy_reference_fields": invalid_strategy_reference_fields,
            })

    # Preserve and reconcile every explicit trade_id relation in V1's ledger.
    # Missing targets must be reported; silently omitting a dangling edge would
    # make an incomplete historical graph look like a fully archived one.
    by_id = {}
    for table in ("rs_trade", "rs_fill", "rs_order", "rs_position"):
        if table not in table_names:
            continue
        _, records, pks = source_rows[table]
        by_id[table] = {str(row.get(pks[0])): row for row in records}
    result_by_identity = {
        (item["source_table"], item["source_key"]): item for item in results
    }
    for table in ("rs_fill", "rs_order", "rs_position"):
        if table not in table_names:
            continue
        _, records, pks = source_rows[table]
        for record in records:
            source_key = canonical_json({column: record.get(column) for column in pks})
            relationship = None
            trade_id = record.get("trade_id")
            required = table in {"rs_fill", "rs_position"}
            if trade_id is None or not str(trade_id).strip():
                if required:
                    relationship = {
                        "field": "trade_id", "target_table": "rs_trade",
                        "status": "missing_required_reference",
                    }
            elif str(trade_id) not in by_id.get("rs_trade", {}):
                relationship = {
                    "field": "trade_id", "target_table": "rs_trade",
                    "target_key": canonical_json({"trade_id": str(trade_id)}),
                    "status": "unresolved_target",
                }
            else:
                target_key = canonical_json({"trade_id": str(trade_id)})
                archive.put_edge(
                    table, source_key, "rs_trade", target_key, "references_trade_id",
                )
                relationship = {
                    "field": "trade_id", "target_table": "rs_trade",
                    "target_key": target_key, "status": "linked",
                }
            result = result_by_identity.get((table, source_key))
            if result is not None and relationship is not None:
                result.setdefault("history_relationships", []).append(relationship)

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
        "invalid_json_reference_field_count": sum(
            len(row.get("invalid_json_reference_fields", [])) for row in results
        ),
        "invalid_strategy_reference_field_count": sum(
            len(row.get("invalid_strategy_reference_fields", [])) for row in results
        ),
        "invalid_strategy_reference_fields": [
            {
                "source_table": row["source_table"],
                "source_key": row["source_key"],
                "columns": row["invalid_strategy_reference_fields"],
            }
            for row in results if row.get("invalid_strategy_reference_fields")
        ],
        "invalid_json_reference_fields": [
            {
                "source_table": row["source_table"],
                "source_key": row["source_key"],
                "columns": row["invalid_json_reference_fields"],
            }
            for row in results if row.get("invalid_json_reference_fields")
        ],
        "results": results, "execution_enabled": False, "acceptance": False,
    }
