"""Read-only reconciliation audit for the separate V1 and V2 SQLite databases."""
from __future__ import annotations

import ast
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote


_SOURCE_HISTORY_TABLES = (
    "fusion_strategy_version", "rs_order", "rs_fill", "rs_position",
    "selection_snapshot", "strategy_ledger",
    "fusion_paper_event", "fusion_paper_order", "fusion_paper_order_event",
    "fusion_paper_fill", "fusion_paper_no_fill",
    "fusion_manual_account", "fusion_manual_position", "fusion_manual_order",
    "fusion_manual_order_event", "fusion_manual_fill", "fusion_manual_stop",
    "fusion_manual_stop_fill", "fusion_manual_stop_event",
)
_TARGET_HISTORY_TABLES = (
    "strategy_assets", "strategy_versions", "strategy_suites",
    "strategy_suite_versions", "suite_snapshots", "strategy_backtest_runs",
    "strategy_backtest_run_events", "strategy_backtest_decision_evidence",
    "paper_accounts", "paper_positions", "paper_orders", "paper_fills", "paper_ledger_events",
)
_SOURCE_ID_KEYS = (
    "legacy_source_id", "source_strategy_id", "legacy_strategy_id",
    "migration_source_id", "source_id", "legacy_id",
)
_SOURCE_VERSION_KEYS = ("legacy_version", "source_version", "legacy_strategy_version")


def _connect_readonly(path: Path) -> sqlite3.Connection:
    resolved = path.resolve()
    uri = f"file:{quote(resolved.as_posix(), safe='/:')}?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    return connection


def _table_names(connection: sqlite3.Connection) -> list[str]:
    return [
        row["name"] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]


def _row_counts(connection: sqlite3.Connection, tables: list[str]) -> dict[str, int]:
    result = {}
    for table in tables:
        escaped = table.replace('"', '""')
        result[table] = int(connection.execute(f'SELECT COUNT(*) FROM "{escaped}"').fetchone()[0])
    return result


def _integrity(connection: sqlite3.Connection) -> dict[str, Any]:
    integrity = [str(row[0]) for row in connection.execute("PRAGMA integrity_check")]
    foreign_keys = [
        {
            "table": str(row[0]), "rowid": row[1],
            "parent": str(row[2]), "fkid": int(row[3]),
        }
        for row in connection.execute("PRAGMA foreign_key_check")
    ]
    return {
        "integrity_check": integrity,
        "foreign_key_violations": foreign_keys,
        "integrity_ok": integrity == ["ok"] and not foreign_keys,
    }


def _json_columns(connection: sqlite3.Connection, table: str) -> list[str]:
    escaped = table.replace('"', '""')
    columns = [row["name"] for row in connection.execute(f'PRAGMA table_info("{escaped}")')]
    return [
        column for column in columns
        if column.lower().endswith(("_json", "_payload", "_metadata", "_definition"))
        or column.lower() in {"metadata", "payload", "definition"}
    ]


def _walk_source_refs(value: Any, refs: list[tuple[str, str | None]]) -> None:
    if isinstance(value, Mapping):
        source_id = next((value.get(key) for key in _SOURCE_ID_KEYS if value.get(key) is not None), None)
        if source_id is not None:
            source_version = next(
                (value.get(key) for key in _SOURCE_VERSION_KEYS if value.get(key) is not None), None
            )
            refs.append((str(source_id), None if source_version is None else str(source_version)))
        for child in value.values():
            _walk_source_refs(child, refs)
    elif isinstance(value, list):
        for child in value:
            _walk_source_refs(child, refs)


def _source_version_keys(connection: sqlite3.Connection) -> tuple[set[tuple[str, str | None]] | None, dict[str, str]]:
    tables = set(_table_names(connection))
    if "fusion_strategy_version" not in tables:
        return None, {}
    columns = {
        row["name"] for row in connection.execute('PRAGMA table_info("fusion_strategy_version")')
    }
    id_column = next((name for name in ("strategy_id", "source_id", "id") if name in columns), None)
    version_column = next((name for name in ("version", "version_no", "strategy_version") if name in columns), None)
    if id_column is None or version_column is None:
        return None, {}
    id_sql = '"' + id_column.replace('"', '""') + '"'
    version_sql = '"' + version_column.replace('"', '""') + '"'
    rows = connection.execute(
        f'SELECT {id_sql},{version_sql} FROM "fusion_strategy_version"'
    ).fetchall()
    return {
        (str(row[0]), None if row[1] is None else str(row[1])) for row in rows
    }, {"id_column": id_column, "version_column": version_column}


def _migration_ledger_keys(
    connection: sqlite3.Connection, tables: list[str],
) -> tuple[set[tuple[str, str | None]], list[dict[str, str]]]:
    keys: set[tuple[str, str | None]] = set()
    schemas = []
    for table in tables:
        escaped = table.replace('"', '""')
        columns = {row["name"] for row in connection.execute(f'PRAGMA table_info("{escaped}")')}
        id_column = next(
            (name for name in ("source_id", "legacy_source_id", "source_strategy_id", "legacy_strategy_id")
             if name in columns), None,
        )
        version_column = next(
            (name for name in ("source_version", "legacy_version", "strategy_version", "version")
             if name in columns), None,
        )
        if id_column is None or version_column is None:
            continue
        id_sql = '"' + id_column.replace('"', '""') + '"'
        version_sql = '"' + version_column.replace('"', '""') + '"'
        for row in connection.execute(f'SELECT {id_sql},{version_sql} FROM "{escaped}"'):
            keys.add((str(row[0]), None if row[1] is None else str(row[1])))
        schemas.append({"table": table, "source_id_column": id_column,
                        "source_version_column": version_column})
    return keys, schemas


def _target_source_references(connection: sqlite3.Connection, tables: list[str]) -> dict[str, Any]:
    references: list[tuple[str, str | None]] = []
    scanned_rows = 0
    scanned_columns = []
    for table in tables:
        json_columns = _json_columns(connection, table)
        if not json_columns:
            continue
        escaped_table = table.replace('"', '""')
        escaped_columns = ",".join(f'"{column.replace(chr(34), chr(34)*2)}"' for column in json_columns)
        for row in connection.execute(f'SELECT {escaped_columns} FROM "{escaped_table}"'):
            scanned_rows += 1
            row_references: set[tuple[str, str | None]] = set()
            for raw in row:
                if not isinstance(raw, str) or not raw:
                    continue
                try:
                    parsed = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                found: list[tuple[str, str | None]] = []
                _walk_source_refs(parsed, found)
                row_references.update(found)
            references.extend(sorted(row_references, key=lambda item: (item[0], item[1] or "")))
        scanned_columns.extend(f"{table}.{column}" for column in json_columns)
    counts: dict[tuple[str, str | None], int] = {}
    for reference in references:
        counts[reference] = counts.get(reference, 0) + 1
    duplicates = [
        {"source_id": key[0], "source_version": key[1], "reference_count": count}
        for key, count in sorted(counts.items(), key=lambda item: (item[0][0], item[0][1] or "")) if count > 1
    ]
    return {
        "references": [
            {"source_id": key[0], "source_version": key[1], "reference_count": count}
            for key, count in sorted(counts.items(), key=lambda item: (item[0][0], item[0][1] or ""))
        ],
        "duplicate_source_references": duplicates,
        "unique_source_reference_count": len(counts),
        "scanned_json_rows": scanned_rows,
        "scanned_json_columns": sorted(set(scanned_columns)),
    }


def _static_legacy_strategy_inventory() -> dict[str, Any]:
    repository_root = Path(__file__).resolve().parents[3]
    presets_path = repository_root / "backend" / "stock_analysis" / "strategy_set_presets.py"
    lab_path = repository_root / "backend" / "stock_analysis" / "strategy_lab.py"
    inventory: dict[str, Any] = {"strategy_set_presets": [], "strategy_lab": []}
    try:
        presets_tree = ast.parse(presets_path.read_text(encoding="utf-8"))
        for node in ast.walk(presets_tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if any(isinstance(target, ast.Name) and target.id == "PRESETS" for target in targets):
                    value = node.value
                    if isinstance(value, (ast.Tuple, ast.List)):
                        for item in value.elts:
                            if (isinstance(item, ast.Call) and item.args
                                    and isinstance(item.args[0], ast.Constant)
                                    and isinstance(item.args[0].value, str)):
                                inventory["strategy_set_presets"].append(item.args[0].value)
        lab_tree = ast.parse(lab_path.read_text(encoding="utf-8"))
        for node in ast.walk(lab_tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if any(isinstance(target, ast.Name) and target.id == "STRATEGIES" for target in targets):
                    if isinstance(node.value, ast.Dict):
                        inventory["strategy_lab"] = [
                            key.value for key in node.value.keys
                            if isinstance(key, ast.Constant) and isinstance(key.value, str)
                        ]
        inventory["available"] = True
    except (OSError, SyntaxError, UnicodeError):
        inventory["available"] = False
    inventory["strategy_set_presets"] = sorted(set(inventory["strategy_set_presets"]))
    inventory["strategy_lab"] = sorted(set(inventory["strategy_lab"]))
    inventory["total_static_source_ids"] = (
        len(inventory["strategy_set_presets"]) + len(inventory["strategy_lab"])
    )
    return inventory


def audit_strategy_migration_databases(
    v1_database: str | Path,
    v2_database: str | Path,
) -> dict[str, Any]:
    """Audit two distinct database files without modifying either database.

    This report does not infer that a source row was migrated merely because a
    target row exists. Proven source-to-target mapping requires explicit source
    identifiers in target metadata or a migration ledger.
    """
    v1_path, v2_path = Path(v1_database), Path(v2_database)
    if v1_path.resolve() == v2_path.resolve():
        raise ValueError("V1 and V2 must remain separate SQLite database files")
    if not v1_path.is_file() or not v2_path.is_file():
        raise FileNotFoundError("both V1 and V2 SQLite database files must exist")

    with closing(_connect_readonly(v1_path)) as v1, closing(_connect_readonly(v2_path)) as v2:
        v1_tables, v2_tables = _table_names(v1), _table_names(v2)
        v1_counts, v2_counts = _row_counts(v1, v1_tables), _row_counts(v2, v2_tables)
        v1_integrity, v2_integrity = _integrity(v1), _integrity(v2)
        source_counts = {name: v1_counts[name] for name in _SOURCE_HISTORY_TABLES if name in v1_counts}
        target_counts = {name: v2_counts[name] for name in _TARGET_HISTORY_TABLES if name in v2_counts}
        migration_tables = [name for name in v2_tables if "migration" in name.lower() or "import_ledger" in name.lower()]
        migration_counts = {name: v2_counts[name] for name in migration_tables}
        source_refs = _target_source_references(
            v2, ["strategy_versions"] if "strategy_versions" in v2_tables else []
        )
        source_version_count = source_counts.get("fusion_strategy_version")
        source_keys, source_key_columns = _source_version_keys(v1)
        target_ref_keys = {
            (item["source_id"], item["source_version"])
            for item in source_refs["references"]
        }
        static_inventory = _static_legacy_strategy_inventory()
        target_source_ids = {item["source_id"] for item in source_refs["references"]}
        static_source_ids = set(static_inventory["strategy_set_presets"]) | set(static_inventory["strategy_lab"])
        static_unmapped_ids = (
            sorted(static_source_ids - target_source_ids) if static_inventory["available"] else None
        )
        unmapped_source_keys = (
            sorted(source_keys - target_ref_keys, key=lambda item: (item[0], item[1] or ""))
            if source_keys is not None else None
        )
        unknown_target_refs = (
            sorted(target_ref_keys - source_keys, key=lambda item: (item[0], item[1] or ""))
            if source_keys is not None else None
        )
        ledger_keys, ledger_key_schemas = _migration_ledger_keys(v2, migration_tables)
        has_migration_ledger = bool(migration_tables) and sum(migration_counts.values()) > 0
        ledger_mapping_complete = source_keys is not None and ledger_keys == source_keys
        source_to_target_mapping_proven = (
            bool(source_keys)
            and not unmapped_source_keys
            and not unknown_target_refs
            and ledger_mapping_complete
            and has_migration_ledger
            and not source_refs["duplicate_source_references"]
        )
        return {
            "schema_version": 1,
            "read_only": True,
            "databases": {
                "v1": {"path": str(v1_path.resolve()), "table_count": len(v1_tables),
                       "row_counts": v1_counts, **v1_integrity},
                "v2": {"path": str(v2_path.resolve()), "table_count": len(v2_tables),
                       "row_counts": v2_counts, **v2_integrity},
            },
            "source_history_counts": source_counts,
            "target_history_counts": target_counts,
            "migration_ledger_counts": migration_counts,
            "static_legacy_strategy_inventory": {
                **static_inventory,
                "unmapped_source_ids": static_unmapped_ids,
            },
            "source_reference_audit": {
                **source_refs,
                "source_key_columns": source_key_columns,
                "unmapped_source_versions": unmapped_source_keys,
                "unknown_target_source_references": unknown_target_refs,
                "migration_ledger_key_schemas": ledger_key_schemas,
                "migration_ledger_mapping_complete": ledger_mapping_complete,
            },
            "acceptance": {
                "separate_database_files": True,
                "v1_integrity_ok": v1_integrity["integrity_ok"],
                "v2_integrity_ok": v2_integrity["integrity_ok"],
                "foreign_keys_clean": (
                    not v1_integrity["foreign_key_violations"]
                    and not v2_integrity["foreign_key_violations"]
                ),
                "migration_ledger_present": has_migration_ledger,
                "source_version_rows_identified": source_version_count is not None,
                "source_to_target_mapping_proven": source_to_target_mapping_proven,
                "static_source_ids_mapped": (
                    static_inventory["available"] and not static_unmapped_ids
                ),
                "duplicate_source_references_absent": not source_refs["duplicate_source_references"],
                "historical_references_proven": False,
            },
            "limitations": [
                "This audit is read-only and never merges the V1 and V2 databases.",
                "Source/target row-count equality is not proof of semantic migration.",
                "Historical combo, snapshot, order, fill and review linkage requires explicit source IDs and a complete migration ledger.",
                "Static PRESETS and strategy_lab definitions are inventoried from source code; they are not counted as database rows.",
                "Current order/account/position rows do not reconstruct historical point-in-time state without append-only events.",
            ],
        }


__all__ = ["audit_strategy_migration_databases"]
