"""Same-input V1/V2 replay execution and Fusion Paper evidence capture.

The service freezes one canonical input package, supplies an independent copy to
both production runners, captures persisted V1 Fusion Paper lifecycle evidence,
and feeds the resulting evidence into the full replay parity comparator.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import hashlib
import json
import math
import sqlite3
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import quote
from zoneinfo import ZoneInfo

from backend.strategy_v2.application.full_replay_parity import run_full_replay_parity


def _normalize(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("replay inputs must not contain non-finite numbers")
        return round(value, 10)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError("replay input datetimes must be timezone-aware")
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): _normalize(v) for k, v in sorted(value.items(), key=lambda pair: str(pair[0]))}
    if isinstance(value, (list, tuple)):
        return [_normalize(v) for v in value]
    if hasattr(value, "item"):
        return _normalize(value.item())
    raise TypeError(f"unsupported replay input type: {type(value).__name__}")


def canonical_json(value: Any) -> str:
    return json.dumps(_normalize(value), sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def canonical_order_key(
    code: Any, side: Any, signal_timestamp: Any,
    *, naive_zone: ZoneInfo | None = ZoneInfo("Asia/Shanghai"),
) -> str:
    if isinstance(signal_timestamp, datetime):
        parsed = signal_timestamp
    elif isinstance(signal_timestamp, str):
        parsed = datetime.fromisoformat(signal_timestamp.replace("Z", "+00:00"))
    else:
        raise ValueError("canonical order identity requires a signal Bar timestamp")
    if parsed.tzinfo is None:
        if naive_zone is None:
            raise ValueError("canonical order identity requires a timezone-aware signal Bar timestamp")
        parsed = parsed.replace(tzinfo=naive_zone)
    return "ord-" + sha256({
        "code": str(code or "").strip(),
        "side": str(side or "").upper(),
        "signal_timestamp": parsed.astimezone(ZoneInfo("UTC")).isoformat(),
    })[:32]


def build_replay_fingerprint(
    *,
    market_snapshot: Mapping[str, Any],
    strategy_parameters: Mapping[str, Any],
    bars: Sequence[Mapping[str, Any]],
    execution_parameters: Mapping[str, Any],
    trade_inputs: Mapping[str, Any],
    event_inputs: Mapping[str, Any],
    review_settings: Mapping[str, Any],
    binding: Mapping[str, Any],
    bar_components: Sequence[Mapping[str, Any]],
    replay_scope: Mapping[str, Any],
    feature_specs: Mapping[str, Any],
    node_contracts: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    provider_capabilities: Mapping[str, Any],
    cross_asset_alignment: Mapping[str, Any],
    runtime_versions: Mapping[str, Any],
) -> dict[str, Any]:
    contract_inputs = {
        "feature_specs": feature_specs,
        "node_contracts": node_contracts,
        "provider_capabilities": provider_capabilities,
        "cross_asset_alignment": cross_asset_alignment,
        "runtime_versions": runtime_versions,
    }
    if any(not value for name, value in contract_inputs.items() if name != "node_contracts"):
        raise ValueError("replay fingerprint requires non-empty feature, provider, alignment and runtime contracts")
    if not isinstance(node_contracts, (Mapping, list, tuple)):
        raise ValueError("replay node_contracts must be a mapping or a sequence of contracts")
    if not bars:
        raise ValueError("same-input replay requires at least one bar")
    timestamps = []
    previous = None
    for bar in bars:
        if not isinstance(bar, Mapping):
            raise ValueError("replay bars must be objects")
        if not {"open", "high", "low", "close", "volume"}.issubset(bar):
            raise ValueError("replay fingerprint requires complete OHLCV bars")
        stamp = bar.get("timestamp")
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00")) if isinstance(stamp, str) else stamp
        if not isinstance(parsed, datetime) or parsed.tzinfo is None:
            raise ValueError("all replay bars require timezone-aware timestamps")
        if previous is not None and parsed <= previous:
            raise ValueError("replay bars must be strictly increasing and unique")
        previous = parsed
        timestamps.append(parsed.isoformat())
    if any("components" in bar for bar in bars):
        raise ValueError("replay Bar payload must not embed decision components; use bar_components")
    if len(bar_components) != len(bars):
        raise ValueError("same-input replay requires one decision component case per Bar")
    return {
        "fingerprint_schema_version": 2,
        "contract_binding_status": "complete",
        "market_snapshot_hash": sha256(market_snapshot),
        "bar_content_hash": sha256(bars),
        "strategy_parameters_hash": sha256(strategy_parameters),
        "bar_sequence_hash": sha256(timestamps),
        "execution_parameters_hash": sha256(execution_parameters),
        "trade_input_hash": sha256(trade_inputs),
        "event_input_hash": sha256(event_inputs),
        "review_settings_hash": sha256(review_settings),
        "suite_binding_hash": sha256(binding),
        "bar_component_input_hash": sha256(bar_components),
        "replay_scope_hash": sha256(replay_scope),
        "feature_spec_contract_hash": sha256(feature_specs),
        "node_contract_manifest_hash": sha256(node_contracts),
        "provider_capability_hash": sha256(provider_capabilities),
        "cross_asset_alignment_hash": sha256(cross_asset_alignment),
        "runtime_versions_hash": sha256(runtime_versions),
    }


def read_only_sqlite_connection_factory(database_path: str | Path) -> Callable[[], sqlite3.Connection]:
    """Return a dedicated read-only connection factory (never a thread-local store.connect)."""
    resolved = Path(database_path).resolve()
    uri = f"file:{quote(resolved.as_posix(), safe='/:')}?mode=ro"

    def connect() -> sqlite3.Connection:
        connection = sqlite3.connect(uri, uri=True, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        return connection

    return connect


class FusionPaperReplayEvidenceCollector:
    """Read-only export using a dedicated connection factory, not thread-local store.connect()."""

    def __init__(self, connection_factory: Callable[[], sqlite3.Connection]):
        self._connection_factory = connection_factory

    def collect(
        self,
        *,
        start: datetime,
        end: datetime,
        strategy_id: str | None = None,
        strategy_version: int | None = None,
    ) -> dict[str, Any]:
        if start.tzinfo is None or end.tzinfo is None or start >= end:
            raise ValueError("Fusion Paper evidence range must be timezone-aware and non-empty")
        clauses = ["datetime(o.signal_at) < datetime(?)", "datetime(o.expires_at) >= datetime(?)"]
        args: list[Any] = [end.isoformat(), start.isoformat()]
        if strategy_id is not None:
            clauses.append("o.strategy_id = ?")
            args.append(strategy_id)
        if strategy_version is not None:
            clauses.append("o.strategy_version = ?")
            args.append(int(strategy_version))
        where = " AND ".join(clauses)
        conn = self._connection_factory()
        try:
            orders = conn.execute(
                f"""SELECT o.order_id,o.strategy_id,o.strategy_version,o.code,o.side,
                           o.signal_at,o.expires_at,o.requested_quantity,o.filled_quantity,
                           o.status,o.position_id
                    FROM fusion_paper_order o WHERE {where}
                    ORDER BY o.signal_at,o.order_id""",
                args,
            ).fetchall()
            order_fields = (
                "order_id", "strategy_id", "strategy_version", "code", "side",
                "signal_at", "expires_at", "requested_quantity", "filled_quantity",
                "status", "position_id",
            )
            order_rows = [dict(zip(order_fields, row)) for row in orders]
            order_ids = [row["order_id"] for row in order_rows]
            decision_clauses = ["datetime(occurred_at) >= datetime(?)", "datetime(occurred_at) < datetime(?)"]
            decision_args: list[Any] = [start.isoformat(), end.isoformat()]
            if strategy_id is not None:
                decision_clauses.append("strategy_id = ?")
                decision_args.append(strategy_id)
            if strategy_version is not None:
                decision_clauses.append("strategy_version = ?")
                decision_args.append(int(strategy_version))
            decision_rows = conn.execute(
                """SELECT event_id,event_type,code,strategy_id,strategy_version,occurred_at,
                          market_regime,signal_score,price,quantity,amount,pnl,reason,payload_json
                   FROM fusion_paper_event WHERE """
                + " AND ".join(decision_clauses) + " ORDER BY occurred_at,event_id",
                decision_args,
            ).fetchall()
            decision_fields = (
                "event_id", "event_type", "code", "strategy_id", "strategy_version",
                "occurred_at", "market_regime", "signal_score", "price", "quantity",
                "amount", "pnl", "reason", "payload_json",
            )
            decision_events = []
            for row in decision_rows:
                item = dict(zip(decision_fields, row))
                try:
                    item["payload"] = json.loads(item.pop("payload_json") or "{}")
                except (TypeError, ValueError):
                    item["payload"] = None
                    item["payload_malformed"] = True
                decision_events.append(item)
            if not order_ids:
                return {
                    "orders": [], "order_events": [], "fills": [], "no_fills": [],
                    "decision_events": decision_events, "positions": [],
                    "coverage": {"order_count": 0, "event_count": 0, "fill_count": 0},
                }
            marks = ",".join("?" for _ in order_ids)
            event_rows = conn.execute(
                f"""SELECT e.event_id,e.order_id,e.event_type,e.occurred_at,e.status,
                           e.requested_quantity,e.filled_quantity,e.remaining_quantity,
                           e.reason,e.payload_json,o.side
                    FROM fusion_paper_order_event e
                    JOIN fusion_paper_order o ON o.order_id=e.order_id
                    WHERE e.order_id IN ({marks}) AND datetime(e.occurred_at) < datetime(?)
                    ORDER BY e.occurred_at,e.event_id""",
                [*order_ids, end.isoformat()],
            ).fetchall()
            events = []
            sequence_by_order: dict[str, int] = {}
            for row in event_rows:
                event_id, order_id, event_type, occurred_at, status, requested, filled, remaining, reason, payload, side = row
                sequence = sequence_by_order.get(order_id, 0)
                sequence_by_order[order_id] = sequence + 1
                events.append({
                    "event_id": event_id, "order_key": order_id,
                    "event_sequence": sequence, "bar_timestamp": occurred_at,
                    "side": str(side).upper(), "event": event_type or status,
                    "status": status, "filled_quantity": int(filled),
                    "remaining_quantity": int(remaining), "requested_quantity": int(requested),
                    "cancel_reason": reason or "",
                    "payload": json.loads(payload or "{}"),
                })
            fill_rows = conn.execute(
                f"""SELECT f.fill_id,f.order_id,f.bar_at,f.price,f.quantity,f.fee,
                           f.slippage,o.side,o.code
                    FROM fusion_paper_fill f
                    JOIN fusion_paper_order o ON o.order_id=f.order_id
                    WHERE f.order_id IN ({marks}) AND datetime(f.bar_at) < datetime(?)
                    ORDER BY f.bar_at,f.fill_id""",
                [*order_ids, end.isoformat()],
            ).fetchall()
            fills = [{
                "fill_id": row[0], "event_key": row[1], "order_id": row[1],
                "bar_timestamp": row[2], "effective_price": float(row[3]),
                "quantity": int(row[4]), "fee": float(row[5]),
                "slippage": float(row[6]), "side": str(row[7]).upper(), "code": row[8],
            } for row in fill_rows]
            no_fill_rows = conn.execute(
                f"""SELECT no_fill_id,order_id,bar_at,reason
                    FROM fusion_paper_no_fill WHERE order_id IN ({marks}) AND datetime(bar_at) < datetime(?)
                    ORDER BY bar_at,no_fill_id""",
                [*order_ids, end.isoformat()],
            ).fetchall()
            no_fills = [{
                "no_fill_id": row[0], "order_id": row[1],
                "bar_timestamp": row[2], "reason": row[3],
            } for row in no_fill_rows]
            position_ids = sorted({row["position_id"] for row in order_rows if row["position_id"]})
            positions = []
            if position_ids:
                pmarks = ",".join("?" for _ in position_ids)
                position_rows = conn.execute(
                    f"""SELECT position_id,code,entry_at,entry_price,quantity,entry_fee,
                               status,exit_at,exit_price,exit_fee,realized_pnl,exit_quantity
                        FROM fusion_paper_position WHERE position_id IN ({pmarks})
                        ORDER BY entry_at,position_id""",
                    position_ids,
                ).fetchall()
                fields = (
                    "position_id", "code", "entry_at", "entry_price", "quantity", "entry_fee",
                    "status", "exit_at", "exit_price", "exit_fee", "realized_pnl", "exit_quantity",
                )
                positions = [dict(zip(fields, row)) for row in position_rows]
            events_by_order: dict[str, list[dict[str, Any]]] = {}
            for event in events:
                events_by_order.setdefault(event["order_key"], []).append(event)
            all_orders_have_created_events = all(
                events_by_order.get(order["order_id"])
                and events_by_order[order["order_id"]][0]["event"] == "created"
                for order in order_rows
            )
            all_order_fill_totals_match = all(
                events_by_order.get(order["order_id"])
                and sum(fill["quantity"] for fill in fills if fill["order_id"] == order["order_id"])
                    == events_by_order[order["order_id"]][-1]["filled_quantity"]
                for order in order_rows
            )
            canonical_keys: dict[str, str] = {}
            key_owners: dict[str, str] = {}
            for order in order_rows:
                order_id = str(order["order_id"])
                stable_key = canonical_order_key(order["code"], order["side"], order["signal_at"])
                if stable_key in key_owners and key_owners[stable_key] != order_id:
                    raise ValueError("Fusion Paper evidence has ambiguous duplicate orders for the same instrument/side/Bar")
                canonical_keys[order_id] = stable_key
                key_owners[stable_key] = order_id
                order["canonical_order_key"] = stable_key
            for event in events:
                raw_order_id = str(event["order_key"])
                event["order_id"] = raw_order_id
                event["order_key"] = canonical_keys[raw_order_id]
            for fill in fills:
                fill["event_key"] = canonical_keys[str(fill["order_id"])]
            return {
                "orders": order_rows, "order_events": events, "fills": fills,
                "no_fills": no_fills, "decision_events": decision_events, "positions": positions,
                "order_snapshot_scope": "current_persisted_state_not_point_in_time",
                "position_snapshot_scope": "current_persisted_state_not_point_in_time",
                "coverage": {
                    "order_count": len(order_rows), "event_count": len(events),
                    "fill_count": len(fills), "no_fill_count": len(no_fills),
                    "position_count": len(positions),
                    "all_orders_have_created_events": all_orders_have_created_events,
                    "all_order_fill_totals_match_as_of_end": all_order_fill_totals_match,
                },
            }
        finally:
            conn.close()



    def collect_manual(
        self,
        *,
        start: datetime,
        end: datetime,
        account_id: str | None = None,
    ) -> dict[str, Any]:
        """Export manual-account orders/fills; do not invent missing historical transitions."""
        if start.tzinfo is None or end.tzinfo is None or start >= end:
            raise ValueError("manual-paper evidence range must be timezone-aware and non-empty")
        clauses = ["datetime(o.signal_at) < datetime(?)", "datetime(o.expires_at) >= datetime(?)"]
        args: list[Any] = [end.isoformat(), start.isoformat()]
        if account_id is not None:
            clauses.append("o.account_id = ?")
            args.append(account_id)
        where = " AND ".join(clauses)
        conn = self._connection_factory()
        try:
            order_rows = conn.execute(
                f"""SELECT o.order_id,o.account_id,o.code,o.side,o.order_type,o.limit_price,
                           o.requested_quantity,o.filled_quantity,o.reserved_cash,
                           o.reserved_quantity,o.stop_price,o.risk_amount,o.risk_pct,
                           o.status,o.signal_at,o.expires_at,o.reason
                    FROM fusion_manual_order o WHERE {where}
                    ORDER BY o.signal_at,o.order_id""",
                args,
            ).fetchall()
            fields = (
                "order_id", "account_id", "code", "side", "order_type", "limit_price",
                "requested_quantity", "filled_quantity", "reserved_cash", "reserved_quantity",
                "stop_price", "risk_amount", "risk_pct", "status", "signal_at", "expires_at", "reason",
            )
            orders = [dict(zip(fields, row)) for row in order_rows]
            order_ids = [row["order_id"] for row in orders]
            if not order_ids:
                return {
                    "orders": [], "fills": [], "stop_fills": [], "positions": [],
                    "lifecycle_events": [],
                    "coverage": {
                        "order_count": 0, "fill_count": 0,
                        "historical_lifecycle_complete": False,
                        "lifecycle_gap": "manual orders do not persist a complete append-only lifecycle stream",
                    },
                }
            marks = ",".join("?" for _ in order_ids)
            fill_rows = conn.execute(
                f"""SELECT f.fill_id,f.order_id,f.bar_at,f.price,f.quantity,f.fee,f.slippage,
                           o.account_id,o.code,o.side
                    FROM fusion_manual_fill f
                    JOIN fusion_manual_order o ON o.order_id=f.order_id
                    WHERE f.order_id IN ({marks}) AND f.bar_at < ? ORDER BY f.bar_at,f.fill_id""",
                [*order_ids, end.isoformat()],
            ).fetchall()
            fills = [{
                "fill_id": row[0], "order_id": row[1], "event_key": row[1],
                "bar_timestamp": row[2], "effective_price": float(row[3]),
                "quantity": int(row[4]), "fee": float(row[5]), "slippage": float(row[6]),
                "account_id": row[7], "code": row[8], "side": row[9],
            } for row in fill_rows]
            lifecycle_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='fusion_manual_order_event'"
            ).fetchone()
            lifecycle_events = []
            if lifecycle_table:
                lifecycle_rows = conn.execute(
                    f"""SELECT e.event_id,e.order_id,e.event_type,e.occurred_at,e.status,
                               e.requested_quantity,e.filled_quantity,e.remaining_quantity,e.reason,o.side
                        FROM fusion_manual_order_event e
                        JOIN fusion_manual_order o ON o.order_id=e.order_id
                        WHERE e.order_id IN ({marks}) AND datetime(e.occurred_at) < datetime(?)
                        ORDER BY e.occurred_at,e.event_id""",
                    [*order_ids, end.isoformat()],
                ).fetchall()
                sequence_by_order: dict[str, int] = {}
                for row in lifecycle_rows:
                    event_id, order_key, event_type, occurred_at, status, requested, filled, remaining, reason, side = row
                    sequence = sequence_by_order.get(order_key, 0)
                    sequence_by_order[order_key] = sequence + 1
                    lifecycle_events.append({
                        "event_id": event_id, "order_key": order_key,
                        "event_sequence": sequence, "bar_timestamp": occurred_at,
                        "side": str(side).upper(), "event": event_type, "status": status,
                        "requested_quantity": int(requested), "filled_quantity": int(filled),
                        "remaining_quantity": int(remaining), "cancel_reason": reason or "",
                    })
            lifecycle_by_order: dict[str, list[dict[str, Any]]] = {}
            for event in lifecycle_events:
                lifecycle_by_order.setdefault(event["order_key"], []).append(event)
            def lifecycle_is_complete(order: Mapping[str, Any]) -> bool:
                rows = lifecycle_by_order.get(order["order_id"], [])
                requested = int(order["requested_quantity"])
                if not rows or rows[0]["event"] != "created":
                    return False
                previous_filled = 0
                previous_remaining = requested
                previous_timestamp = None
                for event in rows:
                    stamp = datetime.fromisoformat(
                        str(event["bar_timestamp"]).replace("Z", "+00:00")
                    )
                    if (
                        event["requested_quantity"] != requested
                        or event["filled_quantity"] < previous_filled
                        or event["remaining_quantity"] > previous_remaining
                        or event["filled_quantity"] + event["remaining_quantity"] != requested
                        or (previous_timestamp is not None and stamp < previous_timestamp)
                    ):
                        return False
                    previous_filled = event["filled_quantity"]
                    previous_remaining = event["remaining_quantity"]
                    previous_timestamp = stamp
                fill_total = sum(
                    item["quantity"] for item in fills if item["order_id"] == order["order_id"]
                )
                return rows[-1]["filled_quantity"] == fill_total

            lifecycle_complete = bool(lifecycle_table) and all(
                lifecycle_is_complete(order) for order in orders
            )
            stop_rows = conn.execute(
                f"""SELECT sf.fill_id,s.parent_order_id,sf.bar_at,sf.price,sf.quantity,
                           sf.fee,sf.slippage,s.account_id,s.code
                    FROM fusion_manual_stop_fill sf
                    JOIN fusion_manual_stop s ON s.stop_id=sf.stop_id
                    WHERE s.parent_order_id IN ({marks}) AND datetime(sf.bar_at) < datetime(?)
                    ORDER BY sf.bar_at,sf.fill_id""",
                [*order_ids, end.isoformat()],
            ).fetchall()
            stop_fills = [{
                "fill_id": row[0], "order_id": row[1], "event_key": row[1] + ":stop",
                "bar_timestamp": row[2], "effective_price": float(row[3]),
                "quantity": int(row[4]), "fee": float(row[5]), "slippage": float(row[6]),
                "account_id": row[7], "code": row[8], "side": "SELL", "stop_loss": True,
            } for row in stop_rows]
            account_ids = sorted({row["account_id"] for row in orders})
            amarks = ",".join("?" for _ in account_ids)
            account_rows = conn.execute(
                f"""SELECT account_id,initial_cash,available_cash,frozen_cash,realized_pnl,status
                    FROM fusion_manual_account WHERE account_id IN ({amarks})""",
                account_ids,
            ).fetchall()
            accounts = [{
                "account_id": row[0], "initial_cash": row[1], "available_cash": row[2],
                "frozen_cash": row[3], "realized_pnl": row[4], "status": row[5],
            } for row in account_rows]
            position_rows = conn.execute(
                f"""SELECT position_id,account_id,code,quantity,average_cost,entry_fee,
                           last_price,realized_pnl,opened_at,updated_at
                    FROM fusion_manual_position WHERE account_id IN ({amarks})
                    ORDER BY opened_at,position_id""",
                account_ids,
            ).fetchall()
            positions = [{
                "position_id": row[0], "account_id": row[1], "code": row[2],
                "quantity": row[3], "average_cost": row[4], "entry_fee": row[5],
                "last_price": row[6], "realized_pnl": row[7],
                "opened_at": row[8], "updated_at": row[9],
            } for row in position_rows]
            stop_event_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='fusion_manual_stop_event'"
            ).fetchone()
            stop_events = []
            if stop_event_table:
                stop_ids = [row[0] for row in conn.execute(
                    f"SELECT stop_id FROM fusion_manual_stop WHERE parent_order_id IN ({marks})",
                    order_ids,
                ).fetchall()]
                if stop_ids:
                    smarks = ",".join("?" for _ in stop_ids)
                    stop_event_rows = conn.execute(
                        f"""SELECT event_id,stop_id,event_type,occurred_at,payload_json
                            FROM fusion_manual_stop_event WHERE stop_id IN ({smarks}) AND datetime(occurred_at) < datetime(?)
                            ORDER BY occurred_at,event_id""",
                        [*stop_ids, end.isoformat()],
                    ).fetchall()
                    stop_events = [{
                        "event_id": row[0], "stop_id": row[1], "event_type": row[2],
                        "occurred_at": row[3], "payload": json.loads(row[4] or "{}"),
                    } for row in stop_event_rows]
            canonical_keys: dict[str, str] = {}
            key_owners: dict[str, str] = {}
            for order in orders:
                order_id = str(order["order_id"])
                stable_key = canonical_order_key(order["code"], order["side"], order["signal_at"])
                if stable_key in key_owners and key_owners[stable_key] != order_id:
                    raise ValueError("manual Paper evidence has ambiguous duplicate orders for the same instrument/side/Bar")
                canonical_keys[order_id] = stable_key
                key_owners[stable_key] = order_id
                order["canonical_order_key"] = stable_key
            for event in lifecycle_events:
                raw_order_id = str(event["order_key"])
                event["order_id"] = raw_order_id
                event["order_key"] = canonical_keys[raw_order_id]
            for fill in fills:
                fill["event_key"] = canonical_keys[str(fill["order_id"])]
            return {
                "orders": orders, "fills": fills, "stop_fills": stop_fills,
                "accounts": accounts, "positions": positions,
                "position_snapshot_scope": "current_persisted_state_not_point_in_time",
                "lifecycle_events": lifecycle_events, "stop_events": stop_events,
                "coverage": {
                    "order_count": len(orders), "fill_count": len(fills),
                    "stop_fill_count": len(stop_fills), "account_count": len(accounts),
                    "position_count": len(positions),
                    "all_order_fill_totals_match_as_of_end": all(
                        sum(item["quantity"] for item in fills if item["order_id"] == order["order_id"])
                        == int(order["filled_quantity"])
                        for order in orders
                    ),
                    "historical_lifecycle_complete": lifecycle_complete,
                    "lifecycle_gap": None if lifecycle_complete else (
                        "legacy/manual order lifecycle events are missing or do not reconcile to current status"
                    ),
                },
            }
        finally:
            conn.close()


class SameInputReplayService:
    """Execute injected production V1/V2 replay runners against one frozen input."""

    def __init__(
        self,
        *,
        v1_runner: Callable[[Mapping[str, Any]], Mapping[str, Any]],
        v2_runner: Callable[[Mapping[str, Any]], Mapping[str, Any]],
        evidence_collector: FusionPaperReplayEvidenceCollector | None = None,
    ):
        self._v1_runner = v1_runner
        self._v2_runner = v2_runner
        self._evidence_collector = evidence_collector

    def run(self, replay_input: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(replay_input, Mapping):
            raise TypeError("replay_input must be a mapping")
        required = (
            "market_snapshot", "strategy_parameters", "bars", "execution_parameters",
            "trade_inputs", "event_inputs", "review_settings", "binding",
            "market_snapshot_id", "bar_components", "replay_scope",
            "feature_specs", "node_contracts", "provider_capabilities",
            "cross_asset_alignment", "runtime_versions",
        )
        missing = [key for key in required if key not in replay_input]
        if missing:
            raise ValueError(f"same-input replay input missing: {missing}")
        fingerprint = build_replay_fingerprint(**{
            key: replay_input[key] for key in (
                "market_snapshot", "strategy_parameters", "bars", "execution_parameters",
                "trade_inputs", "event_inputs", "review_settings", "binding",
                "bar_components", "replay_scope", "feature_specs", "node_contracts",
                "provider_capabilities", "cross_asset_alignment", "runtime_versions",
            )
        })
        frozen = deepcopy(dict(replay_input))
        frozen["input_fingerprint"] = fingerprint
        before = sha256(frozen)
        # Runners receive independent copies so neither side can mutate the other's inputs.
        v1_result = self._v1_runner(deepcopy(frozen))
        if sha256(frozen) != before:
            raise RuntimeError("frozen replay input changed during V1 execution")
        v2_result = self._v2_runner(deepcopy(frozen))
        if sha256(frozen) != before:
            raise RuntimeError("frozen replay input changed during V2 execution")
        for label, result in (("V1", v1_result), ("V2", v2_result)):
            if not isinstance(result, Mapping):
                raise TypeError(f"{label} replay runner must return an evidence mapping")
        # Require both runners to report the exact same frozen fingerprint.
        for label, result in (("V1", v1_result), ("V2", v2_result)):
            supplied = result.get("input_fingerprint")
            if supplied != fingerprint:
                raise ValueError(f"{label} runner did not attest to the exact shared input fingerprint")
        captured_evidence: dict[str, Any] = {}
        if self._evidence_collector is not None:
            scope = frozen["replay_scope"]
            start_value, end_value = scope.get("start"), scope.get("end")
            start = datetime.fromisoformat(start_value.replace("Z", "+00:00")) if isinstance(start_value, str) else start_value
            end = datetime.fromisoformat(end_value.replace("Z", "+00:00")) if isinstance(end_value, str) else end_value
            if not isinstance(start, datetime) or not isinstance(end, datetime):
                raise ValueError("persisted Fusion Paper capture requires replay_scope start/end datetimes")
            if start.tzinfo is None or end.tzinfo is None or start >= end:
                raise ValueError("persisted Fusion Paper capture requires a valid timezone-aware replay window")
            captured_evidence["fusion_paper"] = self._evidence_collector.collect(
                start=start, end=end,
                strategy_id=scope.get("strategy_id"),
                strategy_version=scope.get("strategy_version"),
            )
            if scope.get("account_id") is not None:
                captured_evidence["manual_paper"] = self._evidence_collector.collect_manual(
                    start=start, end=end, account_id=str(scope["account_id"]),
                )
            # Persisted V1 evidence is the fallback only when the V1 runner does
            # not provide its own immutable execution stream.
            if not v1_result.get("order_events"):
                v1_result = {**v1_result, "order_events": captured_evidence["fusion_paper"]["order_events"]}
            if not v1_result.get("fills"):
                v1_result = {**v1_result, "fills": captured_evidence["fusion_paper"]["fills"]}
        case = {
            "binding": frozen["binding"],
            "market_snapshot_id": frozen["market_snapshot_id"],
            "replay_scope": frozen["replay_scope"],
            "input_fingerprint": fingerprint,
            "bars": frozen["bars"],
            "v1_order_events": v1_result.get("order_events", []),
            "v2_order_events": v2_result.get("order_events", []),
            "v1_fills": v1_result.get("fills", []),
            "v2_fills": v2_result.get("fills", []),
            "v1_selection_events": v1_result.get("selection_events", []),
            "v2_selection_events": v2_result.get("selection_events", []),
            "v1_economic_ledger": v1_result.get("economic_ledger", {}),
            "v2_economic_ledger": v2_result.get("economic_ledger", {}),
            "v1_review": v1_result.get("review"),
            "v2_review": v2_result.get("review"),
            "v2_fifo_reconstruction": (
                v2_result.get("fifo_reconstruction")
                or (v2_result.get("report", {}).get("fifo_reconstruction")
                    if isinstance(v2_result.get("report"), Mapping) else None)
            ),
            "fingerprint_evidence": {
                key: frozen[key] for key in (
                    "market_snapshot", "strategy_parameters", "execution_parameters",
                    "trade_inputs", "event_inputs", "review_settings",
                )
            },
            "contract_evidence": {
                key: frozen[key] for key in (
                    "feature_specs", "node_contracts", "provider_capabilities",
                    "cross_asset_alignment", "runtime_versions",
                )
            },
        }
        # Decision inputs are frozen once and shared; engine outputs remain independent.
        bar_components = frozen["bar_components"]
        if not isinstance(bar_components, list) or len(bar_components) != len(case["bars"]):
            raise ValueError("same-input replay requires exactly one shared component case per Bar")
        for index, components in enumerate(bar_components):
            if not isinstance(components, Mapping):
                raise ValueError(f"bar component case {index} must be an object")
            case["bars"][index]["components"] = components
        result = run_full_replay_parity(case)
        if captured_evidence:
            result["captured_evidence"] = captured_evidence
        return result


__all__ = [
    "FusionPaperReplayEvidenceCollector", "SameInputReplayService",
    "build_replay_fingerprint", "canonical_json", "sha256",
]
