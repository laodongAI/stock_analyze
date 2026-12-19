"""Read-only feasibility audit for mapping RS history into V2 paper-ledger tables.

This module deliberately does not guess source columns or synthesize missing
order/run/snapshot identities. It reports whether the live V1 schema contains
the exact provenance needed by the V2 native ledger.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
import json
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
    "rs_fill": {"fill_id", "bar_at", "quantity", "price", "fee"},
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
        "idempotency_key", "execution_sequence",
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
    connection.execute("BEGIN")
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


def audit_closed_rs(db: sqlite3.Connection) -> dict[str, Any]:
    """Check historical closed rounds only. Never authorize native execution."""
    def account(row):
        return row["strategy_id"], row["version"], row["source"]

    def position(row):
        return row["strategy_id"], row["version"], row["trade_id"], row["code"]

    def number(value):
        amount = Decimal(str(value))
        if not amount.is_finite():
            raise ValueError("not finite")
        return amount

    try:
        orders = {row["order_id"]: row for row in db.execute("SELECT * FROM rs_order")}
        positions = list(db.execute("SELECT * FROM rs_position"))
        trades = list(db.execute("SELECT * FROM rs_trade"))
        accounts = list(db.execute("SELECT * FROM rs_account"))
        if not orders or not trades or not accounts:
            return {"status": "insufficient_evidence"}
        if (any(r["status"] != "closed" or r["quantity"] != 0 for r in positions)
                or any(r["status"] != "filled" for r in orders.values())):
            return {"status": "not_closed"}
        errors = Counter()
        totals = Counter()
        flows = Counter()
        rounds = defaultdict(Counter)
        fills = 0
        for row in db.execute("SELECT * FROM rs_fill"):
            fills += 1
            oid = json.loads(row["detail_json"])["order_id"]
            order = orders.get(oid)
            side = row["side"]
            qty, price, fee = map(number, (row["quantity"], row["price"], row["fee"]))
            if (not order or position(order) != position(row) or order["side"] != side
                    or side not in ("BUY", "SELL") or qty <= 0 or qty != int(qty)
                    or price <= 0 or fee < 0):
                errors["fill"] += 1
                continue
            totals[oid] += qty
            delta = (1 if side == "SELL" else -1) * qty * price - fee
            flows[account(row)] += delta
            lot = rounds[account(row), position(row)]
            lot[side] += qty
            lot[side + "_fee"] += fee
            lot["pnl"] += delta
        for oid, order in orders.items():
            if not totals[oid] or totals[oid] != order["quantity"] or totals[oid] != order["filled"]:
                errors["order"] += 1
        if Counter(map(position, positions)) != Counter(map(position, trades)):
            errors["position"] += 1
        for row in trades:
            lot = rounds.pop((account(row), position(row)), None)
            # V1 rounds PnL to cents and each side's fees to four places.
            if (not lot or lot["BUY"] != row["quantity"] or lot["SELL"] != row["quantity"]
                    or abs(lot["pnl"] - number(row["pnl"])) > Decimal("0.00500001")
                    or abs(lot["BUY_fee"] - number(row["entry_fee"])) > Decimal("0.00005001")
                    or abs(lot["SELL_fee"] - number(row["exit_fee"])) > Decimal("0.00005001")):
                errors["trade"] += 1
        for row in accounts:
            expected = number(row["initial_cash"]) + flows.pop(account(row), 0)
            if abs(number(row["cash"]) - expected) > Decimal("0.000001"):
                errors["cash"] += 1
        if rounds or flows:
            errors["unbound"] += len(rounds) + len(flows)
        return {"status": "mismatch" if errors else "balanced", "errors": dict(errors),
                "orders": len(orders), "fills": fills, "trades": len(trades),
                "positions": len(positions), "accounts": len(accounts)}
    except (sqlite3.OperationalError, InvalidOperation, IndexError, KeyError, ValueError, TypeError):
        return {"status": "insufficient_evidence"}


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
        # A fill must resolve to an actual order. The legacy RS fill schema may
        # carry this explicit link in detail_json; trade_id is not an order ID.
        fill_link_coverage = {
            "total": 0, "linked": 0, "missing_order_reference": 0,
            "unresolved_order_reference": 0, "link_source": None,
        }
        if "rs_fill" in source:
            fill_columns = set(source["rs_fill"]["columns"])
            if "order_id" in fill_columns:
                fill_link_coverage["link_source"] = "rs_fill.order_id"
            elif "detail_json" in fill_columns:
                fill_link_coverage["link_source"] = "rs_fill.detail_json.order_id"
            fill_rows = source_connection.execute('SELECT * FROM "rs_fill"').fetchall()
            fill_link_coverage["total"] = len(fill_rows)
            known_orders = set()
            if "rs_order" in source and "order_id" in source["rs_order"]["columns"]:
                known_orders = {
                    str(row[0]) for row in source_connection.execute(
                        'SELECT "order_id" FROM "rs_order" WHERE "order_id" IS NOT NULL'
                    ).fetchall()
                }
            for row in fill_rows:
                values = dict(row)
                order_ref = values.get("order_id")
                if order_ref is None or not str(order_ref).strip():
                    raw_detail = values.get("detail_json")
                    try:
                        detail = json.loads(raw_detail) if raw_detail else {}
                    except (TypeError, ValueError, UnicodeDecodeError):
                        detail = {}
                    order_ref = detail.get("order_id") if isinstance(detail, dict) else None
                if order_ref is None or not str(order_ref).strip():
                    fill_link_coverage["missing_order_reference"] += 1
                elif str(order_ref) not in known_orders:
                    fill_link_coverage["unresolved_order_reference"] += 1
                else:
                    fill_link_coverage["linked"] += 1
            if (
                fill_link_coverage["missing_order_reference"]
                or fill_link_coverage["unresolved_order_reference"]
            ):
                fill_plan["status"] = "blocked_fill_order_link_unproven"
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
        # V2 reconstructs FIFO lots from immutable fills; it does not need a
        # mutable lot table. The persisted execution sequence and immutability
        # triggers are the required chronology/evidence contract.
        fill_target_columns = set(target.get("paper_fills", {}).get("columns", []))
        immutable_fill_triggers = {
            str(row[0]) for row in target_connection.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='paper_fills'"
            ).fetchall()
        }
        fifo_ready = (
            "execution_sequence" in fill_target_columns
            and {"paper_fills_no_update", "paper_fills_no_delete"}.issubset(immutable_fill_triggers)
        )
        return {
            "source_database": str(Path(v1_database_path).expanduser().resolve()),
            "target_database": str(Path(v2_database_path).expanduser().resolve()),
            "closed_rs_economics": audit_closed_rs(source_connection),
            "source_schema": {key: source.get(key) for key in SOURCE_TABLES},
            "target_schema": {key: target.get(key) for key in TARGET_TABLES + ("paper_position_lots",)},
            "mappings": plans,
            "fill_order_link_coverage": fill_link_coverage,
            "fifo_reconstruction": {
                "status": "available" if fifo_ready else "not_available",
                "execution_sequence_column": "execution_sequence" in fill_target_columns,
                "immutable_fill_triggers": sorted(immutable_fill_triggers),
                "method": "rebuild_round_trips_from_immutable_fills",
                "reason": None if fifo_ready else (
                    "FIFO replay requires a persisted fill execution_sequence and immutable paper_fills triggers."
                ),
                "position_display_cost": "aggregate_average_price",
            },
            "schema_mapping_ready": all(
                item["status"] == "schema_candidate_only"
                for item in plans if item["target_table"] is not None
            ) and fifo_ready,
            "native_mapping_ready": (
                all(item["status"] == "schema_candidate_only"
                    for item in plans if item["target_table"] is not None)
                and fifo_ready
                and all(next(item["source_row_count"] for item in plans
                             if item["source_table"] == table) > 0
                        for table in ("rs_account", "rs_order", "rs_fill", "rs_position"))
                and fill_link_coverage["linked"] == fill_link_coverage["total"]
                and fill_link_coverage["total"] > 0
            ),
            "writes_performed": False,
            "execution_enabled": False,
            "acceptance": False,
        }
    finally:
        source_connection.close()
        target_connection.close()


__all__ = ["build_rs_native_ledger_mapping_plan"]
