"""Exhaustive, read-only inventory of legacy strategy sources.

Every source record is identified and hashed before any migration is accepted.
V2 destination tables are reported separately and never counted as V1 sources.
"""
from __future__ import annotations

from infrastructure.persistence.sqlite import strategy_v2_database_path

import hashlib
import json
from collections import Counter
from collections.abc import Mapping
from typing import Any

from stock_analysis import strategy_lab
from backend.strategy_v2.infrastructure.v1_source_database import open_v1_source_readonly
from infrastructure.persistence.repositories import v1_strategy_set_store
from backend.strategy_v2.infrastructure.strategy_repository import content_hash
from stock_analysis.paper_strategy_presets import PRESETS as PAPER_PRESETS
from stock_analysis.strategy_set_presets import PRESETS as STRATEGY_SET_PRESETS
from backend.strategy_v2.infrastructure.v1_migration_repository import audit_native_migration_database


def _canonical_digest(value: Any) -> str:
    """Use the exact canonical serializer used by V2 migration manifests."""
    return content_hash(value)


def _table_names(conn) -> set[str]:
    return {str(row[0]) for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()}


def _table_count(conn, tables: set[str], name: str) -> int:
    if name not in tables:
        return 0
    return int(conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0])


def _fusion_versions(conn, tables: set[str], page_size: int = 500) -> tuple[list[dict], int]:
    """Read every immutable fusion version by keyset pagination (no 2,000-row cap)."""
    if "fusion_strategy_version" not in tables:
        return [], 0
    total = _table_count(conn, tables, "fusion_strategy_version")
    records: list[dict] = []
    page_size = max(1, int(page_size))
    cursor: tuple[str, int] | None = None
    while True:
        if cursor is None:
            rows = conn.execute(
                """SELECT strategy_id,version,name,description,config_json,execution_json,created_at
                   FROM fusion_strategy_version
                   ORDER BY strategy_id,version LIMIT ?""",
                (page_size,),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT strategy_id,version,name,description,config_json,execution_json,created_at
                   FROM fusion_strategy_version
                   WHERE strategy_id>? OR (strategy_id=? AND version>?)
                   ORDER BY strategy_id,version LIMIT ?""",
                (cursor[0], cursor[0], cursor[1], page_size),
            ).fetchall()
        if not rows:
            break
        for row in rows:
            raw = {
                "strategy_id": str(row[0]), "version": int(row[1]),
                "name": str(row[2] or ""), "description": str(row[3] or ""),
                "config_json": str(row[4] or "{}"),
                "execution_json": str(row[5] or "{}"), "created_at": str(row[6] or ""),
            }
            try:
                config = json.loads(raw["config_json"])
                execution = json.loads(raw["execution_json"])
                parse_status = "valid"
            except (TypeError, ValueError):
                config, execution, parse_status = None, None, "invalid_json"
            snapshot = ({**raw, "config": config, "execution": execution}
                        if parse_status == "valid" else raw)
            records.append({
                "strategy_id": raw["strategy_id"], "version": raw["version"],
                "name": raw["name"], "description": raw["description"],
                "created_at": raw["created_at"], "source_digest": _canonical_digest(snapshot),
                "parse_status": parse_status,
                "config": config, "execution": execution,
            })
        cursor = (str(rows[-1][0]), int(rows[-1][1]))
    return records, total


def _research_catalog() -> list[dict]:
    builder_ids = {
        "daily_vol_breakout": "_build_daily_breakout",
        "macro_regime_hold": "_build_macro_hold",
        "swing_low": "_build_swing_low",
        "t0_turn": "_build_t0_turn",
        "micro_vwap_reversion": "_build_vwap_reversion",
        "shadow_shrink": "_event_shadow",
        "market_regime": "_event_regime",
    }
    result = []
    for key, spec in sorted(strategy_lab.STRATEGIES.items()):
        params = {}
        for name, item in sorted(spec.params.items()):
            params[name] = {
                "values": list(item.values), "default": item.default, "label": item.label,
            }
        snapshot = {
            "key": spec.key, "name": spec.name, "timeframe": spec.timeframe,
            "kind": spec.kind, "evidence": spec.evidence,
            "description": spec.description, "params": params,
            "min_trades": spec.min_trades, "intraday_only": spec.intraday_only,
            "optimizable": spec.optimizable, "needs_macro": spec.needs_macro,
            "builder_id": builder_ids.get(key),
        }
        result.append({
            **snapshot, "strategy_id": str(key), "version": 1,
            "source": "stock_analysis.strategy_lab.STRATEGIES",
            "source_digest": _canonical_digest(snapshot),
            "migration_class": "event_research" if spec.kind == "event" else "trade_research",
        })
    return result


def _paper_preset_inventory() -> list[dict]:
    result = []
    for item in PAPER_PRESETS:
        snapshot = json.loads(json.dumps(item, ensure_ascii=False, sort_keys=True, allow_nan=False))
        source = {
            "strategy_id": str(item.get("strategy_id") or ""),
            "name": str(item.get("name") or ""),
            "description": str(item.get("description") or ""),
            "config": item.get("config") or {},
            "execution": item.get("execution") or {},
            "version": 1,
            "source_snapshot": snapshot,
        }
        result.append({
            "strategy_id": source["strategy_id"],
            "version": 1, "name": source["name"],
            "source": "stock_analysis.paper_strategy_presets.PRESETS",
            "source_digest": _canonical_digest(source), "snapshot": snapshot,
            "semantic_fields": ["strategy_id", "name", "description", "config", "execution"],
        })
    return result


def _legacy_typed_strategy_inventory(conn, tables: set[str]) -> dict[str, Any]:
    """Inventory V1 typed definitions, versions, lifecycle events and validation evidence."""
    required = {
        "strategy_definition", "strategy_definition_version",
        "strategy_lifecycle_event", "strategy_validation_evidence",
    }
    present = required.intersection(tables)

    def read_rows(table: str, order_by: str) -> list[dict[str, Any]]:
        if table not in tables:
            return []
        cursor = conn.execute(f'SELECT * FROM "{table}" ORDER BY {order_by}')
        names = [str(item[0]) for item in cursor.description]
        return [dict(zip(names, tuple(row), strict=True)) for row in cursor.fetchall()]

    definitions = {
        str(row.get("strategy_id")): row
        for row in read_rows("strategy_definition", "strategy_id")
    }
    events_by_version: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for row in read_rows("strategy_lifecycle_event", "event_id"):
        key = (str(row.get("strategy_id") or ""), int(row.get("version") or 0))
        events_by_version.setdefault(key, []).append(row)
    evidence_by_version: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for row in read_rows("strategy_validation_evidence", "evidence_id"):
        key = (str(row.get("strategy_id") or ""), int(row.get("version") or 0))
        evidence_by_version.setdefault(key, []).append(row)

    records = []
    invalid_json_fields = []
    for version_row in read_rows("strategy_definition_version", "strategy_id,version"):
        strategy_id = str(version_row.get("strategy_id") or "")
        version = int(version_row.get("version") or 0)
        key = (strategy_id, version)
        try:
            snapshot = json.loads(version_row.get("snapshot_json") or "{}")
            parse_status = "valid"
        except (TypeError, ValueError, UnicodeDecodeError):
            snapshot = None
            parse_status = "invalid_json"
            invalid_json_fields.append({
                "strategy_id": strategy_id, "version": version,
                "field": "snapshot_json", "reason": "invalid_source_json",
            })
        source_snapshot = {
            "definition": definitions.get(strategy_id),
            "version": version_row,
            "snapshot": snapshot,
            "lifecycle_events": events_by_version.get(key, []),
            "validation_evidence": evidence_by_version.get(key, []),
        }
        definition = definitions.get(strategy_id) or {}
        records.append({
            "strategy_id": strategy_id, "version": version,
            "kind": str(version_row.get("kind") or definition.get("kind") or "unknown"),
            "name": str(definition.get("name") or strategy_id),
            "lifecycle": str(version_row.get("lifecycle") or ""),
            "parse_status": parse_status,
            "source_digest": _canonical_digest(source_snapshot),
            "snapshot": source_snapshot,
            "lifecycle_event_count": len(events_by_version.get(key, [])),
            "validation_evidence_count": len(evidence_by_version.get(key, [])),
        })

    versioned_ids = {str(row.get("strategy_id") or "") for row in records}
    orphan_definitions = [
        row for strategy_id, row in definitions.items() if strategy_id not in versioned_ids
    ]
    return {
        "tables_present": sorted(present),
        "table_counts": {table: _table_count(conn, tables, table) for table in sorted(required)},
        "definition_count": len(definitions),
        "version_count": len(records),
        "lifecycle_event_count": sum(len(rows) for rows in events_by_version.values()),
        "validation_evidence_count": sum(len(rows) for rows in evidence_by_version.values()),
        "orphan_definition_count": len(orphan_definitions),
        "orphan_definitions": orphan_definitions,
        "invalid_json_fields": invalid_json_fields,
        "records": records,
        "migration_status": "native_importer_available_execution_blocked_parity_pending",
    }


def _source_manifest_reconciliation(source_families: dict[str, list[dict]],
                                       manifest_records: list[dict]) -> dict[str, Any]:
    """Reconcile every source identity and also report stale/unexpected manifest rows."""
    manifest_index = {
        (str(row["source_family"]), str(row["source_id"]), int(row["source_version"])): row
        for row in manifest_records
    }
    expected_keys: set[tuple[str, str, int]] = set()
    report = {}
    for family, records in source_families.items():
        imported = aliases = archived_only = excluded = missing = mismatched = unknown = invalid_alias = 0
        details = []
        for source in records:
            source_id = str(source["strategy_id"])
            version = int(source["version"])
            expected_digest = str(source["source_digest"])
            identity = (family, source_id, version)
            expected_keys.add(identity)
            entry = manifest_index.get(identity)
            status = "missing"
            manifest_status = None
            if entry is None:
                missing += 1
            elif str(entry.get("source_digest") or "") != expected_digest:
                status = "digest_mismatch"
                manifest_status = str(entry.get("status") or "")
                mismatched += 1
            else:
                manifest_status = str(entry.get("status") or "unknown")
                status = manifest_status
                if status == "imported_blocked":
                    imported += 1
                elif status == "deduplicated_alias":
                    alias_ref = (entry.get("targets") or {}).get("alias_of")
                    valid_alias = isinstance(alias_ref, Mapping)
                    canonical = None
                    if valid_alias:
                        try:
                            canonical_key = (
                                str(alias_ref.get("source_family") or ""),
                                str(alias_ref.get("source_id") or ""),
                                int(alias_ref.get("source_version") or 0),
                            )
                        except (TypeError, ValueError, OverflowError):
                            canonical_key = None
                        canonical = manifest_index.get(canonical_key) if canonical_key else None
                        valid_alias = (
                            canonical is not None
                            and canonical.get("status") == "imported_blocked"
                        )
                    if valid_alias:
                        alias_targets = entry.get("targets") or {}
                        canonical_targets = canonical.get("targets") or {}
                        valid_alias = (
                            isinstance(alias_targets, Mapping)
                            and isinstance(canonical_targets, Mapping)
                            and bool(canonical_targets.get("assets"))
                            and bool(canonical_targets.get("suite_id"))
                            and bool(canonical_targets.get("suite_version"))
                            and alias_targets.get("assets", {}) == canonical_targets.get("assets", {})
                            and alias_targets.get("suite_id") == canonical_targets.get("suite_id")
                            and alias_targets.get("suite_version") == canonical_targets.get("suite_version")
                        )
                    if valid_alias:
                        aliases += 1
                    else:
                        status = "invalid_alias_target"
                        invalid_alias += 1
                elif status == "archived_only_blocked":
                    # Unsupported legacy kinds are still fully accounted for as
                    # immutable raw history, but are not native executable assets.
                    archived_only += 1
                elif status.startswith("excluded_"):
                    excluded += 1
                else:
                    unknown += 1
            details.append({
                "source_id": source_id, "source_version": version,
                "expected_digest": expected_digest, "status": status,
                "manifest_status": manifest_status,
                "alias_validated": status == "deduplicated_alias",
            })
        accounted = imported + aliases + archived_only + excluded
        report[family] = {
            "source_total": len(records), "imported_count": imported,
            "alias_count": aliases, "archived_only_blocked_count": archived_only,
            "excluded_count": excluded,
            "missing_count": missing, "digest_mismatch_count": mismatched,
            "unknown_status_count": unknown,
            "invalid_alias_count": invalid_alias,
            "accounted_count": accounted,
            "unaccounted_count": len(records) - accounted,
            "records": details,
        }

    unexpected = [
        {
            "source_family": family, "source_id": source_id,
            "source_version": version, "status": str(row.get("status") or ""),
            "source_digest": str(row.get("source_digest") or ""),
        }
        for (family, source_id, version), row in sorted(manifest_index.items())
        if (family, source_id, version) not in expected_keys
    ]
    report["__manifest_audit__"] = {
        "manifest_record_count": len(manifest_records),
        "expected_source_record_count": len(expected_keys),
        "unexpected_manifest_record_count": len(unexpected),
        "unexpected_manifest_records": unexpected,
    }
    return report

def _history_inventory(conn, tables: set[str]) -> dict[str, Any]:
    legacy_tables = (
        "rs_strategy_version", "rs_run_config", "rs_event", "rs_trade", "rs_fill",
        "rs_position", "rs_order", "rs_account", "rs_backtest", "rs_review",
        "rs_iteration", "selection_snapshot", "strategy_definition",
        "strategy_definition_version", "strategy_lifecycle_event",
        "strategy_validation_evidence",
    )
    counts = {name: _table_count(conn, tables, name) for name in legacy_tables}
    schema: dict[str, Any] = {}
    references: dict[str, dict[str, int]] = {}
    record_keys: dict[str, list[dict[str, Any]]] = {}
    record_digests: dict[str, list[dict[str, Any]]] = {}
    invalid_json_fields: list[dict[str, Any]] = []

    for table in legacy_tables:
        if table not in tables:
            schema[table] = {"present": False, "columns": [], "primary_key": [], "foreign_keys": []}
            continue
        info = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
        columns = [str(row[1]) for row in info]
        primary_key = [str(row[1]) for row in sorted(
            (row for row in info if int(row[5] or 0) > 0), key=lambda row: int(row[5])
        )]
        foreign_keys = [
            {"id": int(row[0]), "seq": int(row[1]), "table": str(row[2]),
             "from": str(row[3]), "to": str(row[4]), "on_update": str(row[5]),
             "on_delete": str(row[6])}
            for row in conn.execute(f'PRAGMA foreign_key_list("{table}")').fetchall()
        ]
        schema[table] = {
            "present": True, "columns": columns, "primary_key": primary_key,
            "foreign_keys": foreign_keys, "row_count": counts[table],
        }
        if {"strategy_id", "version"}.issubset(set(columns)):
            rows = conn.execute(
                f'SELECT strategy_id,version,COUNT(*) FROM "{table}" GROUP BY strategy_id,version'
            ).fetchall()
            references[table] = {
                f"{row[0]}@v{int(row[1])}": int(row[2]) for row in rows
            }
        if primary_key:
            order_by = ",".join(f'"{column}"' for column in primary_key)
            rows = conn.execute(f'SELECT * FROM "{table}" ORDER BY {order_by}').fetchall()
            names = [str(item[0]) for item in conn.execute(f'SELECT * FROM "{table}" LIMIT 0').description]
            keys, digests = [], []
            for row in rows:
                record = dict(zip(names, tuple(row), strict=True))
                keys.append({key: record.get(key) for key in primary_key})
                primary_key_value = {key: record.get(key) for key in primary_key}
                digests.append({
                    "primary_key": primary_key_value,
                    "source_digest": _canonical_digest(record),
                })
                for column in columns:
                    raw = record.get(column)
                    if not str(column).endswith("_json") or not isinstance(raw, (str, bytes)):
                        continue
                    if not raw or (isinstance(raw, str) and not raw.strip()):
                        continue
                    try:
                        json.loads(raw)
                    except (TypeError, ValueError, UnicodeDecodeError):
                        invalid_json_fields.append({
                            "source_table": table, "primary_key": primary_key_value,
                            "field": column, "reason": "invalid_source_json",
                        })
            record_keys[table] = keys
            record_digests[table] = digests

    strategy_versions = []
    if counts["rs_strategy_version"]:
        rows = conn.execute(
            """SELECT strategy_id,version,name,description,definition_json,parent_version,
                      origin,actor,reason,change_summary_json,attribution_json,rules_digest,created_at
               FROM rs_strategy_version ORDER BY strategy_id,version"""
        ).fetchall()
        for row in rows:
            try:
                definition = json.loads(row[4] or "{}")
                change_summary = json.loads(row[9] or "[]")
                attribution = json.loads(row[10] or "{}")
                parse_status = "valid"
            except (TypeError, ValueError):
                definition, change_summary, attribution = None, None, None
                parse_status = "invalid_json"
            snapshot = {
                "strategy_id": str(row[0]), "version": int(row[1]),
                "name": str(row[2] or ""), "description": str(row[3] or ""),
                "definition": definition, "parent_version": row[5],
                "origin": row[6], "actor": row[7], "reason": row[8],
                "change_summary": change_summary, "attribution": attribution,
                "rules_digest": str(row[11] or ""), "created_at": row[12],
            }
            strategy_versions.append({
                **snapshot, "source_digest": _canonical_digest(snapshot),
                "stored_rules_digest": str(row[11] or ""), "parse_status": parse_status,
            })

    return {
        "table_counts": counts,
        "table_schema": schema,
        "record_primary_keys": record_keys,
        "record_digests": record_digests,
        "invalid_json_field_count": len(invalid_json_fields),
        "invalid_json_fields": invalid_json_fields,
        "strategy_versions": strategy_versions,
        "historical_references_by_strategy_version": references,
    }


def audit_v1_strategy_inventory(*, limit: int = 20000,
                               target_database_path: str | None = None) -> dict[str, Any]:
    """Return exhaustive source records and a separate V2 destination inventory."""
    conn = open_v1_source_readonly()
    tables = _table_names(conn)

    # Do not call the legacy repository facade here: its normal connection
    # bootstraps DDL and additive migrations. Inventory the existing table only.
    if "rs_strategy_version" in tables:
        rows = conn.execute(
            v1_strategy_set_store._SELECT_VERSION + " ORDER BY strategy_id,version"
        ).fetchall()
        set_versions = [
            item for item in (
                v1_strategy_set_store._row_to_version(row) for row in rows
            ) if item
        ]
    else:
        set_versions = []
    set_inventory = []
    for row in set_versions:
        definition = row.get("definition") or {}
        set_inventory.append({
            "strategy_id": str(row.get("strategy_id") or ""),
            "version": int(row.get("version") or 0),
            "name": str(row.get("name") or ""),
            "source_digest": _canonical_digest(definition),
            "stored_rules_digest": str(row.get("rules_digest") or ""),
            "definition": definition,
            "created_at": row.get("created_at"),
        })

    fusion_records, fusion_total = _fusion_versions(conn, tables)
    fusion_ids = sorted({item["strategy_id"] for item in fusion_records})
    research = _research_catalog()
    paper_presets = _paper_preset_inventory()
    history = _history_inventory(conn, tables)
    legacy_typed = _legacy_typed_strategy_inventory(conn, tables)

    # StrategySet presets are a separate in-code source from paper fusion presets.
    set_presets = []
    for item in STRATEGY_SET_PRESETS:
        snapshot = item.to_definition()
        set_presets.append({
            "strategy_id": item.strategy_id, "version": 1, "name": item.name,
            "source_digest": _canonical_digest(snapshot), "definition": snapshot,
        })

    # These combination-selection tables are produced by the V2 selection service.
    v2_selection_tables = {
        name: _table_count(conn, tables, name) for name in (
            "strategy_combo_selection_run", "strategy_combo_selection_item",
            "strategy_combo_selection_change",
        )
    }

    # The legacy typed-strategy tables also live in the V1 file. Query them
    # through the same read-only connection instead of calling a repository
    # facade whose ensure_schema() mutates the source database.
    from stock_analysis import strategy_repository as v2_repository
    if "strategy_definition_version" in tables:
        version_rows = conn.execute(
            """SELECT strategy_id,version,kind,lifecycle,snapshot_json,digest,created_at
               FROM strategy_definition_version
               ORDER BY strategy_id,version LIMIT ?""",
            (max(1, min(int(limit), 20000)),),
        ).fetchall()
        target_versions = [v2_repository._decode(row) for row in version_rows]
    else:
        target_versions = []
    conn.close()
    target_kinds = Counter(str(row.get("kind") or "unknown") for row in target_versions)

    # The backend.strategy_v2 repository is a distinct native target from the
    # older stock_analysis.strategy_repository inventory above.
    native_db_path = strategy_v2_database_path(target_database_path)
    native_target = audit_native_migration_database(native_db_path)

    source_families = {
        "strategy_set_store": set_inventory,
        "strategy_set_presets": set_presets,
        "fusion_strategy_version": fusion_records,
        "paper_strategy_presets": paper_presets,
        "strategy_lab": research,
        "legacy_typed_strategy": legacy_typed["records"],
    }
    source_migration_status = _source_manifest_reconciliation(
        source_families, native_target.get("manifest_records", []),
    )

    rule_engines = {
        "strategy_set_rules": "V1 StrategySet entry/exit rules",
        "paper_intraday_rules": "V1 intraday decision state machine",
        "strategy_sell_policy": "V1 staged MACD sell policy",
        "strategy_fusion": "V1 fusion feature compiler and scoring semantics",
        "strategy_selection": "V1 candidate filtering, scoring and snapshot semantics",
        "paper_strategy_runtime": "V1 paper/replay runtime",
        "strategy_set_engine": "V1 StrategySet paper/backtest runtime",
        "strategy_set_backtest": "V1 StrategySet historical execution adapter",
        "strategy_lab": "V1 trade and event research builders",
    }

    source_records = (
        len(set_inventory) + len(set_presets) + len(fusion_records) + len(research) + len(paper_presets)
        + len(legacy_typed["records"])
    )
    return {
        "source_inventory": {
            "strategy_set_store": {
                "record_count": len(set_inventory), "records": set_inventory,
                "builtin_preset_count": len(set_presets), "builtin_presets": set_presets,
                "source_table": "rs_strategy_version",
                "migration_status": "native importer and per-source manifest implemented; parity pending",
            },
            "fusion_strategy_version": {
                "record_count": len(fusion_records), "strategy_count": len(fusion_ids),
                "strategy_ids": fusion_ids, "records": fusion_records,
                "source_table": "fusion_strategy_version",
                "migration_status": (
                    "native_importer_implemented; per-source manifest reconciliation "
                    "and parity pending"
                ),
            },
            "paper_strategy_presets": {
                "record_count": len(paper_presets), "records": paper_presets,
                "migration_status": "native importer implemented; manifest reconciliation and parity pending",
            },
            "strategy_lab": {
                "record_count": len(research), "trade_count": sum(x["kind"] == "trade" for x in research),
                "event_count": sum(x["kind"] == "event" for x in research),
                "records": research,
                "migration_status": "native research-only catalog importer implemented; parity pending",
            },
            "legacy_typed_strategy": legacy_typed,
            "history_and_references": history,
            "v2_selection_tables_not_v1_sources": v2_selection_tables,
            "rule_engines": rule_engines,
            "source_record_total": source_records,
            "source_migration_status": source_migration_status,
        },
        "v2_target_inventory": {
            "strategy_definition_version_count": len(target_versions),
            "by_kind": dict(sorted(target_kinds.items())),
            "legacy_repository_strategy_definition_version_count": len(target_versions),
            "legacy_repository_by_kind": dict(sorted(target_kinds.items())),
            "legacy_repository_inventory_truncated": len(target_versions) >= limit,
            "native_strategy_v2": native_target,
            "note": (
                "legacy stock_analysis.strategy_repository, native backend.strategy_v2 "
                "repositories, and V2 selection tables are distinct target inventories"
            ),
        },
        "acceptance": {
            "all_v1_sources_migrated": False,
            "all_rule_semantics_equivalent": False,
            "all_source_versions_imported": False,
            "all_historical_bindings_preserved": False,
            "source_inventory_complete": True,
            "unexplained_source_records": None,
            "reason": (
                "Inventory is exhaustive for the currently enumerated source families; "
                "migration manifest, native imports, historical binding parity and V1/V2 "
                "execution parity remain incomplete."
            ),
        },
    }
