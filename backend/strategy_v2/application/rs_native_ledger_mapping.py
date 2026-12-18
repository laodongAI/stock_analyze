"""Read-only feasibility audit for mapping RS history into V2 paper-ledger tables.

This module deliberately does not guess source columns or synthesize missing
order/run/snapshot identities. It reports whether the live V1 schema contains
the exact provenance needed by the V2 native ledger.
"""
from __future__ import annotations

from pathlib import Path
import sqlite3
from typing import Any
from urllib.parse import quote


SOURCE_TABLES = ("rs_order", "rs_fill", "rs_position", "rs_trade", "rs_account")
SOURCE_REQUIRED_COLUMNS = {
    "rs_account": {"account_id", "name", "cash", "frozen_cash", "created_at"},
    "rs_order": {
        "order_id", "account_id", "run_id", "snapshot_id", "code", "side",
        "quantity", "filled_quantity", "remaining_quantity", "status", "signal_at",
        "created_at", "strategy_id", "version", "limit_price", "fee_rate",
    },
    "rs_fill": {"fill_id", "order_id", "bar_at", "quantity", "price", "fee"},
    "rs_position": {"account_id", "code", "quantity", "average_cost", "as_of"},
}
TARGET_TABLES = ("paper_accounts", "paper_orders", "paper_fills", "paper_positions", "paper_ledger_events")

REQUIRED_COLUMNS = {
    "paper_accounts": {"account_id", "name", "cash", "frozen_cash", "created_at"},
    "paper_orders": {
        "order_id", "account_id", "run_id", "snapshot_id", "symbol", "side",
        "quantity", "remaining_quantity", "status", "idempotency_key",
        "signal_timestamp", "strategy_version", "limit_price", "fee_rate", "created_at",
    },
    "paper_fills": {
        "fill_id", "order_id", "timestamp", "quantity", "price", "fee",
        "idempotency_key",
    },
    "paper_positions": {
        "account_id", "symbol", "quantity", "frozen_quantity", "average_price",
    },
    "paper_ledger_events": {
        "event_id", "account_id", "event_type", "reference_id", "amount",
        "quantity", "idempotency_key", "payload_json", "created_at",
    },
}


def _readonly(path: str | Path) -> sqlite3.Connection:
    resolved = Path(path).expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(resolved)
    uri = f"file:{quote(resolved.as_posix(), safe='/:')}?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    return connection


def _schema(connection: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    tables = {
        str(row[0]) for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    result: dict[str, dict[str, Any]] = {}
    for table in sorted(tables):
        columns = connection.execute(f'PRAGMA table_info("{table}")').fetchall()
        result[table] = {
            "columns": [str(row["name"]) for row in columns],
            "primary_key": [
                str(row["name"]) for row in sorted(
                    (item for item in columns if int(item["pk"] or 0) > 0),
                    key=lambda item: int(item["pk"]),
                )
            ],
        }
    return result


def _table_plan(
    source: dict[str, dict[str, Any]],
    target: dict[str, dict[str, Any]],
    source_table: str,
    target_table: str,
    required_source: set[str],
) -> dict[str, Any]:
    source_meta = source.get(source_table)
    target_meta = target.get(target_table)
    if source_meta is None:
        return {
            "source_table": source_table, "target_table": target_table,
            "status": "blocked_source_table_missing", "missing_source_columns": sorted(required_source),
            "missing_target_columns": [],
        }
    if target_meta is None:
        return {
            "source_table": source_table, "target_table": target_table,
            "status": "blocked_target_table_missing",
            "missing_source_columns": sorted(required_source), "missing_target_columns": sorted(REQUIRED_COLUMNS[target_table]),
        }
    source_columns, target_columns = set(source_meta["columns"]), set(target_meta["columns"])
    missing_source = sorted(required_source - source_columns)
    missing_target = sorted(REQUIRED_COLUMNS[target_table] - target_columns)
    status = "schema_candidate_only" if not missing_source and not missing_target else "blocked_schema_mismatch"
    return {
        "source_table": source_table, "target_table": target_table,
        "status": status,
        "source_primary_key": source_meta["primary_key"],
        "source_columns": sorted(source_columns),
        "target_columns": sorted(target_columns),
        "missing_source_columns": missing_source,
        "missing_target_columns": missing_target,
        "note": "Column compatibility is not semantic equivalence; account/run/snapshot links and event chronology still require row-level proof.",
    }


def build_rs_native_ledger_mapping_plan(
    v1_database_path: str | Path,
    v2_database_path: str | Path,
) -> dict[str, Any]:
    """Inspect two existing databases without writing to either file."""
    source_connection = _readonly(v1_database_path)
    target_connection = _readonly(v2_database_path)
    try:
        source = _schema(source_connection)
        target = _schema(target_connection)
        account_plan = _table_plan(
            source, target, "rs_account", "paper_accounts",
            SOURCE_REQUIRED_COLUMNS["rs_account"],
        )
        order_plan = _table_plan(
            source, target, "rs_order", "paper_orders",
            SOURCE_REQUIRED_COLUMNS["rs_order"],
        )
        fill_plan = _table_plan(
            source, target, "rs_fill", "paper_fills",
            SOURCE_REQUIRED_COLUMNS["rs_fill"],
        )
        position_plan = _table_plan(
            source, target, "rs_position", "paper_positions",
            SOURCE_REQUIRED_COLUMNS["rs_position"],
        )
        trade_plan = {
            "source_table": "rs_trade",
            "target_table": None,
            "status": "archive_only_round_trip_record",
            "source_columns": sorted(source.get("rs_trade", {}).get("columns", [])),
            "source_primary_key": source.get("rs_trade", {}).get("primary_key", []),
            "note": "A completed round-trip trade is not an order, fill, or current position. Preserve it as historical evidence; do not synthesize native paper ledger events.",
        }
        plans = [account_plan, order_plan, fill_plan, position_plan, trade_plan]
        for plan in plans:
            required = SOURCE_REQUIRED_COLUMNS.get(plan["source_table"], set())
            source_columns = set(source.get(plan["source_table"], {}).get("columns", []))
            missing_columns = required - source_columns
            null_counts = {}
            if source.get(plan["source_table"]) and not missing_columns:
                for column in sorted(required):
                    quoted = '"' + column.replace('"', '""') + '"'
                    null_counts[column] = int(source_connection.execute(
                        f'SELECT COUNT(*) FROM "{plan["source_table"]}" '
                        f'WHERE {quoted} IS NULL OR TRIM(CAST({quoted} AS TEXT)) = ""'
                    ).fetchone()[0])
            plan["null_required_source_value_counts"] = null_counts
            plan["missing_source_values"] = {
                key: count for key, count in null_counts.items() if count
            }
            if plan["missing_source_values"]:
                plan["status"] = "blocked_required_source_values_missing"
            plan["source_row_count"] = (
                int(source_connection.execute(
                    f'SELECT COUNT(*) FROM "{plan["source_table"]}"'
                ).fetchone()[0])
                if plan["source_table"] in source else 0
            )
        # V2's current paper_positions table stores one aggregate average price,
        # not immutable FIFO acquisition lots. Never certify FIFO mapping here.
        fifo_table_present = "paper_position_lots" in target
        fifo_ready = fifo_table_present and {
            "account_id", "symbol", "source_fill_id", "acquired_at",
            "original_quantity", "remaining_quantity", "unit_cost",
        }.issubset(set(target["paper_position_lots"]["columns"]))
        return {
            "source_database": str(Path(v1_database_path).expanduser().resolve()),
            "target_database": str(Path(v2_database_path).expanduser().resolve()),
            "source_schema": {key: source.get(key) for key in SOURCE_TABLES},
            "target_schema": {key: target.get(key) for key in TARGET_TABLES + ("paper_position_lots",)},
            "mappings": plans,
            "fifo_lot_storage": {
                "status": "available" if fifo_ready else "not_available",
                "table_present": fifo_table_present,
                "reason": None if fifo_ready else (
                    "V2 aggregate paper_positions is not a FIFO lot ledger; "
                    "do not import RS fills as native FIFO fills until lot storage exists."
                ),
            },
            "native_mapping_ready": all(
                item["status"] == "schema_candidate_only"
                for item in plans if item["target_table"] is not None
            ) and fifo_ready,
            "writes_performed": False,
            "execution_enabled": False,
            "acceptance": False,
        }
    finally:
        source_connection.close()
        target_connection.close()


__all__ = ["build_rs_native_ledger_mapping_plan"]
