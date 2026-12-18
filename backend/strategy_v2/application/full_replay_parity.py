"""End-to-end same-input V1/V2 replay parity over bars, orders, fills and review.

This orchestrator uses the production per-bar decision parity adapters, then
compares persisted order/fill evidence and economic account outcomes. V1's
weighted-average ledger and V2's FIFO lots remain distinct accounting methods;
the comparison is on economic outcomes, not lot presentation.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import math
from typing import Any, Mapping, Sequence

from backend.strategy_v2.application.combo_parity import run_combo_execution_parity


_REQUIRED_FINGERPRINTS = (
    "market_snapshot_hash",
    "strategy_parameters_hash",
    "bar_sequence_hash",
    "execution_parameters_hash",
    "trade_input_hash",
    "event_input_hash",
    "review_settings_hash",
    "suite_binding_hash",
    "bar_component_input_hash",
    "replay_scope_hash",
)

_REQUIRED_FINGERPRINTS_V2 = (
    "bar_content_hash", "feature_spec_contract_hash",
    "node_contract_manifest_hash", "provider_capability_hash",
    "cross_asset_alignment_hash", "runtime_versions_hash",
)


def _validate_v2_contract_fingerprint(case: Mapping[str, Any], fingerprint: Mapping[str, Any]) -> None:
    schema_version = fingerprint.get("fingerprint_schema_version", 1)
    if schema_version == 1:
        return
    if schema_version != 2:
        raise ValueError("unsupported replay fingerprint schema version")
    if fingerprint.get("contract_binding_status") != "complete":
        raise ValueError("replay fingerprint contract binding is incomplete")
    missing = [key for key in _REQUIRED_FINGERPRINTS_V2 if not fingerprint.get(key)]
    if missing:
        raise ValueError(f"replay fingerprint v2 contract hashes missing: {missing}")
    evidence = case.get("fingerprint_evidence")
    contracts = case.get("contract_evidence")
    if not isinstance(evidence, Mapping) or not isinstance(contracts, Mapping):
        raise ValueError("replay fingerprint v2 requires input and contract evidence")
    input_hashes = {
        "market_snapshot_hash": "market_snapshot",
        "strategy_parameters_hash": "strategy_parameters",
        "execution_parameters_hash": "execution_parameters",
        "trade_input_hash": "trade_inputs",
        "event_input_hash": "event_inputs",
        "review_settings_hash": "review_settings",
    }
    for hash_key, evidence_key in input_hashes.items():
        if evidence_key not in evidence or fingerprint[hash_key] != _sha256(evidence[evidence_key]):
            raise ValueError(f"{hash_key} does not match frozen replay input evidence")
    contract_hashes = {
        "feature_spec_contract_hash": "feature_specs",
        "node_contract_manifest_hash": "node_contracts",
        "provider_capability_hash": "provider_capabilities",
        "cross_asset_alignment_hash": "cross_asset_alignment",
        "runtime_versions_hash": "runtime_versions",
    }
    for hash_key, evidence_key in contract_hashes.items():
        value = contracts.get(evidence_key)
        if evidence_key == "node_contracts":
            valid_value = isinstance(value, (Mapping, list, tuple))
        else:
            valid_value = bool(value)
        if not valid_value or fingerprint[hash_key] != _sha256(value):
            raise ValueError(f"{hash_key} does not match frozen contract evidence")
    bars = case.get("bars")
    if not isinstance(bars, list):
        raise ValueError("replay fingerprint v2 requires bars")
    bar_payload = [{key: value for key, value in bar.items() if key != "components"}
                   for bar in bars]
    if any(not {"open", "high", "low", "close", "volume"}.issubset(bar)
           for bar in bar_payload):
        raise ValueError("replay fingerprint v2 bars must contain complete OHLCV")
    if fingerprint["bar_content_hash"] != _sha256(bar_payload):
        raise ValueError("bar_content_hash does not match frozen OHLCV bar payload")


_ECONOMIC_LEDGER_FIELDS = (
    "cash",
    "position_quantity",
    "market_value",
    "total_fees",
    "net_asset_value",
    "total_pnl",
)


def _canonical(value: Any) -> str:
    def normalize(item: Any) -> Any:
        if item is None or isinstance(item, (str, int, bool)):
            return item
        if isinstance(item, float):
            if not math.isfinite(item):
                raise ValueError("parity evidence contains a non-finite number")
            return round(item, 10)
        if isinstance(item, datetime):
            if item.tzinfo is None:
                raise ValueError("parity evidence timestamps must be timezone-aware")
            return item.isoformat()
        if isinstance(item, Mapping):
            return {str(key): normalize(val) for key, val in sorted(item.items(), key=lambda pair: str(pair[0]))}
        if isinstance(item, (list, tuple)):
            return [normalize(val) for val in item]
        if hasattr(item, "item"):
            return normalize(item.item())
        raise TypeError(f"unsupported parity evidence type: {type(item).__name__}")

    return json.dumps(normalize(value), sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _sha256(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _compare_order_lifecycle(
    v1_events: Sequence[Mapping[str, Any]],
    v2_events: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    def project(rows: Sequence[Mapping[str, Any]], side: str) -> list[dict[str, Any]]:
        projected = []
        seen_sequences = set()
        per_order_state: dict[str, dict[str, Any]] = {}
        for row in rows:
            if not isinstance(row, Mapping):
                raise ValueError(f"{side} order lifecycle evidence must contain objects")
            key = row.get("order_key")
            if not isinstance(key, str) or not key.strip():
                raise ValueError(f"{side} order lifecycle evidence requires stable order_key")
            sequence = row.get("event_sequence", 0)
            if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 0:
                raise ValueError(f"{side} order event_sequence must be a non-negative integer")
            identity = (key, sequence)
            if identity in seen_sequences:
                raise ValueError(f"{side} order lifecycle has duplicate order_key/event_sequence")
            seen_sequences.add(identity)
            side_value = str(row.get("side") or "").upper()
            event_value = str(row.get("event") or row.get("status") or "").lower()
            status_value = str(row.get("status") or event_value).lower()
            filled = row.get("filled_quantity", 0)
            remaining = row.get("remaining_quantity", 0)
            requested = row.get("requested_quantity")
            stamp = row.get("bar_timestamp")
            stamp_dt = None
            if stamp is not None:
                parsed_stamp = datetime.fromisoformat(stamp.replace("Z", "+00:00")) if isinstance(stamp, str) else stamp
                if not isinstance(parsed_stamp, datetime) or parsed_stamp.tzinfo is None:
                    raise ValueError(f"{side} order bar_timestamp must be timezone-aware")
                stamp_dt = parsed_stamp.astimezone(timezone.utc)
                stamp = stamp_dt.isoformat()
            if side_value not in {"BUY", "SELL"} or not event_value:
                raise ValueError(f"{side} order lifecycle requires a valid side and event/status")
            if (not isinstance(filled, int) or isinstance(filled, bool) or filled < 0
                    or not isinstance(remaining, int) or isinstance(remaining, bool) or remaining < 0):
                raise ValueError(f"{side} order quantities must be non-negative integers")
            if requested is not None and (
                not isinstance(requested, int) or isinstance(requested, bool)
                or requested <= 0 or filled + remaining != requested
            ):
                raise ValueError(f"{side} order requested/filled/remaining quantities are inconsistent")
            previous = per_order_state.get(key)
            if previous is not None:
                if sequence <= previous["sequence"]:
                    raise ValueError(f"{side} order lifecycle sequence must strictly increase")
                if filled < previous["filled"] or remaining > previous["remaining"]:
                    raise ValueError(f"{side} order fill progress regressed across bars")
                if stamp_dt is not None and previous["timestamp"] is not None and stamp_dt < previous["timestamp"]:
                    raise ValueError(f"{side} order lifecycle timestamps regressed across bars")
                if previous["terminal"]:
                    raise ValueError(f"{side} order lifecycle contains an event after terminal state")
            terminal = status_value in {"filled", "cancelled", "expired", "rejected"}
            per_order_state[key] = {
                "sequence": sequence, "filled": filled, "remaining": remaining,
                "timestamp": stamp_dt, "terminal": terminal,
            }
            projected.append({
                "order_key": key,
                "event_sequence": sequence,
                "bar_timestamp": stamp,
                "side": side_value,
                "event": event_value,
                "status": status_value,
                "requested_quantity": requested,
                "filled_quantity": filled,
                "remaining_quantity": remaining,
                "cancel_reason": row.get("cancel_reason"),
            })
        return sorted(projected, key=lambda item: (item["order_key"], item["event_sequence"]))

    left, right = project(v1_events, "V1"), project(v2_events, "V2")
    if not left or not right:
        return {
            "status": "insufficient_data",
            "comparable": False,
            "v1_event_count": len(left),
            "v2_event_count": len(right),
        }
    differences = []
    for index in range(max(len(left), len(right))):
        a = left[index] if index < len(left) else None
        b = right[index] if index < len(right) else None
        if a != b:
            differences.append({"index": index, "v1": a, "v2": b})
    return {
        "status": "parity" if not differences else "diverged",
        "comparable": True,
        "v1_event_count": len(left),
        "v2_event_count": len(right),
        "difference_count": len(differences),
        "differences": differences[:200],
        "v1": left,
        "v2": right,
    }


def _compare_selection_evidence(
    v1_events: Sequence[Mapping[str, Any]],
    v2_events: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    def project(rows: Sequence[Mapping[str, Any]], side: str) -> tuple[dict[str, dict[str, Any]], list[str]]:
        projected: dict[str, dict[str, Any]] = {}
        incomplete: list[str] = []
        for row in rows:
            if not isinstance(row, Mapping):
                raise ValueError(f"{side} selection evidence must contain objects")
            stamp = row.get("bar_timestamp")
            parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00")) if isinstance(stamp, str) else stamp
            if not isinstance(parsed, datetime) or parsed.tzinfo is None or parsed.utcoffset() is None:
                raise ValueError(f"{side} selection evidence requires timezone-aware bar_timestamp")
            key = parsed.astimezone(timezone.utc).isoformat()
            if key in projected:
                raise ValueError(f"{side} selection evidence contains duplicate Bar snapshots")
            selected = row.get("selected_codes")
            count = row.get("candidate_count")
            snapshot_id = row.get("snapshot_id")
            if not isinstance(selected, list):
                raise ValueError(f"{side} selection evidence selected_codes must be a list")
            if any(not isinstance(code, str) or not code.strip() for code in selected):
                raise ValueError(f"{side} selected bond codes must be non-empty strings")
            if len(set(selected)) != len(selected):
                raise ValueError(f"{side} selected bond codes must be unique")
            if len(selected) != 10:
                incomplete.append(f"{side}:{key}:selected_count={len(selected)}")
            if not isinstance(count, int) or isinstance(count, bool) or count < 10:
                incomplete.append(f"{side}:{key}:candidate_count_below_10")
            if not isinstance(snapshot_id, str) or not snapshot_id.strip():
                raise ValueError(f"{side} selection evidence requires a market snapshot ID")
            projected[key] = {
                "selected_codes": list(selected),
                "candidate_count": count,
                "snapshot_id": snapshot_id,
            }
        return projected, incomplete

    left, left_incomplete = project(v1_events, "V1")
    right, right_incomplete = project(v2_events, "V2")
    if not left or not right:
        return {
            "status": "insufficient_data", "comparable": False,
            "v1_snapshot_count": len(left), "v2_snapshot_count": len(right),
            "reason": "both engines must provide at least one complete top-10 selection snapshot",
        }
    incomplete = left_incomplete + right_incomplete
    if incomplete:
        return {
            "status": "insufficient_data", "comparable": False,
            "v1_snapshot_count": len(left), "v2_snapshot_count": len(right),
            "reason": "incomplete top-10 selection evidence",
            "incomplete_evidence": incomplete[:100],
        }
    missing_counterparts = [stamp for stamp in left if stamp not in right]
    if missing_counterparts:
        return {
            "status": "insufficient_data", "comparable": False,
            "v1_snapshot_count": len(left), "v2_snapshot_count": len(right),
            "reason": "V2 is missing selection snapshots at V1 selection timestamps",
            "missing_v2_timestamps": sorted(missing_counterparts),
        }
    differences = []
    # V1's selection pool is refreshed at its configured daily selection Bar;
    # V2 may evaluate the same frozen universe at every decision Bar. Compare
    # V2 only at the V1 selection timestamps, and require an exact counterpart.
    for stamp in sorted(left):
        a, b = left.get(stamp), right.get(stamp)
        if a != b:
            differences.append({"bar_timestamp": stamp, "v1": a, "v2": b})
    return {
        "status": "parity" if not differences else "diverged",
        "comparable": True,
        "v1_snapshot_count": len(left), "v2_snapshot_count": len(right),
        "difference_count": len(differences), "differences": differences[:100],
        "v1": left, "v2": right,
    }


def _aggregate_fills(rows: Sequence[Mapping[str, Any]], side: str) -> dict[str, dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"quantity": 0, "amount": 0.0, "fee": 0.0, "partial_fill_count": 0}
    )
    for row in rows:
        if not isinstance(row, Mapping):
            raise ValueError(f"{side} fill evidence must contain objects")
        key = row.get("event_key")
        if not isinstance(key, str) or not key.strip():
            raise ValueError(f"{side} fill evidence requires stable event_key")
        quantity = row.get("quantity")
        price = row.get("effective_price", row.get("price"))
        fee = row.get("fee", 0.0)
        if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0:
            raise ValueError(f"{side} fill quantity must be a positive integer")
        if (not isinstance(price, (int, float)) or isinstance(price, bool)
                or not math.isfinite(float(price)) or float(price) <= 0):
            raise ValueError(f"{side} fill price must be finite and positive")
        if (not isinstance(fee, (int, float)) or isinstance(fee, bool)
                or not math.isfinite(float(fee)) or float(fee) < 0):
            raise ValueError(f"{side} fill fee must be finite and non-negative")
        item = grouped[key]
        item["quantity"] += quantity
        item["amount"] += quantity * float(price)
        item["fee"] += float(fee)
        item["partial_fill_count"] += 1
    for item in grouped.values():
        item["effective_price"] = item["amount"] / item["quantity"]
        del item["amount"]
    return dict(grouped)


def _compare_fills(
    v1_fills: Sequence[Mapping[str, Any]],
    v2_fills: Sequence[Mapping[str, Any]],
    *,
    price_tolerance: float,
    fee_tolerance: float,
) -> dict[str, Any]:
    left = _aggregate_fills(v1_fills, "V1")
    right = _aggregate_fills(v2_fills, "V2")
    if not left or not right:
        return {
            "status": "insufficient_data",
            "comparable": False,
            "v1_fill_event_count": len(left),
            "v2_fill_event_count": len(right),
        }
    differences = []
    for key in sorted(set(left) | set(right)):
        a, b = left.get(key), right.get(key)
        if a is None or b is None:
            differences.append({"event_key": key, "v1": a, "v2": b, "kind": "missing_event"})
            continue
        delta_price = abs(a["effective_price"] - b["effective_price"])
        delta_fee = abs(a["fee"] - b["fee"])
        if (
            a["quantity"] != b["quantity"]
            or delta_price > price_tolerance
            or delta_fee > fee_tolerance
        ):
            differences.append({
                "event_key": key,
                "quantity": {"v1": a["quantity"], "v2": b["quantity"]},
                "effective_price": {
                    "v1": round(a["effective_price"], 8),
                    "v2": round(b["effective_price"], 8),
                    "delta": round(delta_price, 8),
                },
                "fee": {
                    "v1": round(a["fee"], 8),
                    "v2": round(b["fee"], 8),
                    "delta": round(delta_fee, 8),
                },
                "partial_fill_count": {
                    "v1": a["partial_fill_count"], "v2": b["partial_fill_count"],
                },
            })
    return {
        "status": "parity" if not differences else "diverged",
        "comparable": True,
        "v1_fill_event_count": len(left),
        "v2_fill_event_count": len(right),
        "v1_partial_fill_count": sum(item["partial_fill_count"] for item in left.values()),
        "v2_partial_fill_count": sum(item["partial_fill_count"] for item in right.values()),
        "difference_count": len(differences),
        "differences": differences[:200],
        "tolerances": {"effective_price": price_tolerance, "fee": fee_tolerance},
    }


def _compare_economic_ledgers(
    v1: Mapping[str, Any], v2: Mapping[str, Any],
    fifo_accounting: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    missing = {
        side: [field for field in _ECONOMIC_LEDGER_FIELDS if field not in ledger]
        for side, ledger in (("v1", v1), ("v2", v2))
    }
    if any(missing.values()):
        return {"status": "insufficient_data", "comparable": False, "missing_fields": missing}
    differences = {}
    for field in _ECONOMIC_LEDGER_FIELDS:
        a, b = v1[field], v2[field]
        if (not isinstance(a, (int, float)) or isinstance(a, bool)
                or not isinstance(b, (int, float)) or isinstance(b, bool)
                or not math.isfinite(float(a)) or not math.isfinite(float(b))):
            raise ValueError(f"economic ledger field {field} must be finite numeric")
        tolerance = 1e-6 if field == "position_quantity" else 0.01
        if abs(float(a) - float(b)) > tolerance:
            differences[field] = {
                "v1": float(a), "v2": float(b),
                "delta": float(b) - float(a), "tolerance": tolerance,
            }
    return {
        "status": "parity" if not differences else "diverged",
        "comparable": True,
        "difference_count": len(differences),
        "differences": differences,
        "accounting_methods": {
            "v1": "weighted_average",
            "v2": "fifo_reconstructed_from_immutable_fill_stream",
            "fifo_reconstruction_verified": (
                isinstance(fifo_accounting, Mapping)
                and fifo_accounting.get("status") == "parity"
            ),
            "paper_position_display_cost": "aggregate_average_price",
            "lot_cost_method_equivalent": False,
        },
        "compared_fields": list(_ECONOMIC_LEDGER_FIELDS),
    }


def _audit_fifo_reconstruction(
    reconstruction: Any,
    fills: Sequence[Mapping[str, Any]],
    *,
    replay_scope: Mapping[str, Any],
    snapshot_id: str,
) -> dict[str, Any]:
    """Rebuild FIFO allocations from fills and verify the runner's lot evidence."""
    if not isinstance(reconstruction, Mapping):
        return {"status": "insufficient_data", "comparable": False,
                "reason": "V2 runner did not return its FIFO trade reconstruction."}
    expected_run = replay_scope.get("run_id")
    expected_timeframe = replay_scope.get("timeframe")
    if (
        reconstruction.get("method") != "FIFO"
        or reconstruction.get("run_id") != expected_run
        or reconstruction.get("snapshot_id") != snapshot_id
        or reconstruction.get("timeframe") != expected_timeframe
    ):
        return {"status": "insufficient_data", "comparable": False,
                "reason": "FIFO reconstruction method/run/snapshot/timeframe binding is incomplete."}
    closed = reconstruction.get("closed_trade_lots")
    opened = reconstruction.get("open_lots")
    summary = reconstruction.get("summary")
    if not isinstance(closed, list) or not isinstance(opened, list) or not isinstance(summary, Mapping):
        return {"status": "insufficient_data", "comparable": False,
                "reason": "FIFO reconstruction is missing closed/open lot arrays or summary."}

    normalized = []
    tied: dict[tuple[str, datetime], list[Mapping[str, Any]]] = defaultdict(list)
    seen_fill_ids: set[str] = set()
    for fill in fills:
        if not isinstance(fill, Mapping):
            return {"status": "insufficient_data", "comparable": False,
                    "reason": "V2 fill evidence contains a non-object row."}
        fill_id = fill.get("fill_id")
        quantity = fill.get("quantity")
        side = str(fill.get("side") or "").upper()
        symbol = str(fill.get("symbol") or "").strip()
        raw_stamp = fill.get("bar_timestamp", fill.get("timestamp"))
        try:
            stamp = datetime.fromisoformat(str(raw_stamp).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return {"status": "insufficient_data", "comparable": False,
                    "reason": "V2 FIFO verification requires an ISO-8601 timestamp for every fill."}
        price = fill.get("effective_price", fill.get("price"))
        fee = fill.get("fee")
        sequence = fill.get("execution_sequence")
        if (
            not isinstance(fill_id, str) or not fill_id.strip() or fill_id in seen_fill_ids
            or not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0
            or side not in {"BUY", "SELL"} or not symbol
            or stamp.tzinfo is None
            or not isinstance(price, (int, float)) or isinstance(price, bool)
            or not math.isfinite(float(price)) or float(price) <= 0
            or not isinstance(fee, (int, float)) or isinstance(fee, bool)
            or not math.isfinite(float(fee)) or float(fee) < 0
        ):
            return {"status": "insufficient_data", "comparable": False,
                    "reason": "V2 FIFO fill identity, side, timestamp, price, fee or quantity is invalid."}
        if sequence is not None and (
            not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 0
        ):
            return {"status": "insufficient_data", "comparable": False,
                    "reason": "V2 FIFO execution_sequence must be a non-negative integer."}
        seen_fill_ids.add(fill_id)
        item = {
            "fill_id": fill_id, "quantity": quantity, "side": side,
            "symbol": symbol, "timestamp": stamp.astimezone(timezone.utc),
            "price": float(price), "fee": float(fee), "execution_sequence": sequence,
        }
        normalized.append(item)
        tied.setdefault((symbol, item["timestamp"]), []).append(item)
    if not normalized or not any(item["side"] == "BUY" for item in normalized) or not any(
        item["side"] == "SELL" for item in normalized
    ):
        return {"status": "insufficient_data", "comparable": False,
                "reason": "FIFO parity requires both entry and exit fills."}
    for (symbol, stamp), same_time in tied.items():
        if len(same_time) > 1:
            sequences = [item["execution_sequence"] for item in same_time]
            if any(value is None for value in sequences) or len(set(sequences)) != len(sequences):
                return {"status": "insufficient_data", "comparable": False,
                        "reason": f"Same-symbol fills at {stamp.isoformat()} require unique execution_sequence."}
    normalized.sort(key=lambda item: (
        item["timestamp"], item["symbol"],
        item["execution_sequence"] if item["execution_sequence"] is not None else -1,
        item["fill_id"],
    ))

    queues: dict[str, list[dict[str, Any]]] = defaultdict(list)
    expected_closed: list[tuple[str, str, int, float, float, float]] = []
    for fill in normalized:
        if fill["side"] == "BUY":
            queues[fill["symbol"]].append({
                "fill_id": fill["fill_id"], "remaining": fill["quantity"],
                "unit_cost": fill["price"] + fill["fee"] / fill["quantity"],
            })
            continue
        remaining = fill["quantity"]
        while remaining:
            if not queues[fill["symbol"]]:
                return {"status": "diverged", "comparable": True,
                        "reason": "V2 sell fills exceed the available FIFO entry lots."}
            lot = queues[fill["symbol"]][0]
            matched = min(remaining, lot["remaining"])
            buy = next(item for item in normalized if item["fill_id"] == lot["fill_id"])
            entry_fee = buy["fee"] * matched / buy["quantity"]
            exit_fee = fill["fee"] * matched / fill["quantity"]
            pnl = (fill["price"] * matched - exit_fee) - (
                buy["price"] * matched + entry_fee
            )
            expected_closed.append((
                fill["symbol"], lot["fill_id"], fill["fill_id"], matched,
                round(pnl, 8), round(entry_fee, 8), round(exit_fee, 8),
            ))
            lot["remaining"] -= matched
            remaining -= matched
            if lot["remaining"] == 0:
                queues[fill["symbol"]].pop(0)

    actual_closed = []
    for lot in closed:
        if not isinstance(lot, Mapping):
            return {"status": "insufficient_data", "comparable": False,
                    "reason": "Closed FIFO lot evidence contains a non-object row."}
        if (
            lot.get("run_id") != expected_run or lot.get("snapshot_id") != snapshot_id
            or lot.get("timeframe") != expected_timeframe
            or not isinstance(lot.get("quantity"), int) or isinstance(lot.get("quantity"), bool)
            or lot.get("quantity") <= 0
        ):
            return {"status": "insufficient_data", "comparable": False,
                    "reason": "Closed FIFO lot has invalid run/snapshot/timeframe/quantity binding."}
        try:
            actual_closed.append((
                str(lot["code"]), str(lot["entry_fill_id"]), str(lot["exit_fill_id"]),
                int(lot["quantity"]), round(float(lot["pnl"]), 8),
                round(float(lot["entry_fee"]), 8), round(float(lot["exit_fee"]), 8),
            ))
        except (KeyError, TypeError, ValueError):
            return {"status": "insufficient_data", "comparable": False,
                    "reason": "Closed FIFO lot is missing fill lineage or fee/PnL allocation."}
    expected_open = sorted(
        (symbol, lot["fill_id"], int(lot["remaining"]),
         round(float(lot["unit_cost"]) * int(lot["remaining"]), 8))
        for symbol_lots in queues.values() for lot in symbol_lots if lot["remaining"] > 0
    )
    actual_open = []
    for lot in opened:
        if not isinstance(lot, Mapping):
            return {"status": "insufficient_data", "comparable": False,
                    "reason": "Open FIFO lot evidence contains a non-object row."}
        if (
            lot.get("run_id") != expected_run or lot.get("snapshot_id") != snapshot_id
            or lot.get("timeframe") != expected_timeframe
            or not isinstance(lot.get("remaining_quantity"), int)
            or isinstance(lot.get("remaining_quantity"), bool)
            or lot.get("remaining_quantity") <= 0
        ):
            return {"status": "insufficient_data", "comparable": False,
                    "reason": "Open FIFO lot has invalid run/snapshot/timeframe/quantity binding."}
        try:
            remaining_cost = round(float(lot["remaining_cost"]), 8)
        except (KeyError, TypeError, ValueError):
            return {"status": "insufficient_data", "comparable": False,
                    "reason": "Open FIFO lot is missing its remaining cost basis."}
        actual_open.append((
            str(lot.get("symbol")), str(lot.get("entry_fill_id")),
            int(lot["remaining_quantity"]), remaining_cost,
        ))
    expected_closed_sorted = sorted(expected_closed)
    actual_closed_sorted = sorted(actual_closed)
    if expected_closed_sorted != actual_closed_sorted or sorted(actual_open) != expected_open:
        return {
            "status": "diverged", "comparable": True,
            "reason": "FIFO lot lineage/quantity/fee/PnL does not reconcile to the ordered fill stream.",
            "expected_closed_lots": expected_closed_sorted[:200],
            "actual_closed_lots": actual_closed_sorted[:200],
            "expected_open_lots": expected_open[:200],
            "actual_open_lots": sorted(actual_open)[:200],
        }
    expected_summary = {
        "buy_quantity": sum(item["quantity"] for item in normalized if item["side"] == "BUY"),
        "sell_quantity": sum(item["quantity"] for item in normalized if item["side"] == "SELL"),
        "closed_quantity": sum(item[3] for item in expected_closed),
        "open_quantity": sum(item[2] for item in expected_open),
        "closed_trade_lots": len(expected_closed),
        "open_lots": len(expected_open),
    }
    summary_differences = {
        key: {"expected": value, "actual": summary.get(key)}
        for key, value in expected_summary.items() if summary.get(key) != value
    }
    if summary_differences:
        return {"status": "diverged", "comparable": True,
                "reason": "FIFO reconstruction summary does not reconcile to its lot rows.",
                "summary_differences": summary_differences}
    storage = reconstruction.get("storage_reconciliation")
    lot_count = reconstruction.get("storage_lot_count")
    allocation_count = reconstruction.get("storage_allocation_count")
    storage_status = "parity" if (
        isinstance(storage, Mapping) and storage.get("balanced") is True
        and storage.get("differences") in ([], None)
        and isinstance(lot_count, int) and not isinstance(lot_count, bool) and lot_count >= 0
        and isinstance(allocation_count, int) and not isinstance(allocation_count, bool) and allocation_count >= 0
    ) else ("diverged" if isinstance(storage, Mapping) and storage.get("balanced") is False else "not_proven")
    return {
        "status": "parity", "comparable": True, "method": "FIFO",
        "run_id": expected_run, "snapshot_id": snapshot_id, "timeframe": expected_timeframe,
        "entry_fill_count": sum(item["side"] == "BUY" for item in normalized),
        "exit_fill_count": sum(item["side"] == "SELL" for item in normalized),
        "storage_status": storage_status, "storage_lot_count": lot_count,
        "storage_allocation_count": allocation_count, **expected_summary,
    }


def run_full_replay_parity(case: Mapping[str, Any]) -> dict[str, Any]:
    """Compare a complete frozen replay across decisions, lifecycle, fills and review."""
    if not isinstance(case, Mapping):
        raise TypeError("full replay parity case must be a mapping")
    fingerprint = case.get("input_fingerprint")
    if not isinstance(fingerprint, Mapping):
        raise ValueError("full replay parity requires an input_fingerprint")
    missing = [key for key in _REQUIRED_FINGERPRINTS if not fingerprint.get(key)]
    if missing:
        raise ValueError(f"full replay parity fingerprint missing: {missing}")
    invalid_hashes = [
        key for key in _REQUIRED_FINGERPRINTS
        if not isinstance(fingerprint.get(key), str)
        or len(fingerprint[key]) != 64
        or any(char not in "0123456789abcdef" for char in fingerprint[key].lower())
    ]
    if invalid_hashes:
        raise ValueError(f"full replay parity fingerprints must be SHA-256 hex: {invalid_hashes}")
    bars = case.get("bars")
    if not isinstance(bars, list) or not bars:
        raise ValueError("full replay parity requires a non-empty ordered bars list")
    _validate_v2_contract_fingerprint(case, fingerprint)
    binding = case.get("binding")
    if not isinstance(binding, Mapping):
        raise ValueError("full replay parity requires the exact immutable suite binding")
    if fingerprint["suite_binding_hash"].lower() != _sha256(binding):
        raise ValueError("suite_binding_hash does not match the immutable suite binding")
    replay_scope = case.get("replay_scope")
    if not isinstance(replay_scope, Mapping):
        raise ValueError("full replay parity requires the frozen replay scope")
    if fingerprint["replay_scope_hash"].lower() != _sha256(replay_scope):
        raise ValueError("replay_scope_hash does not match the frozen replay scope")
    market_snapshot_id = case.get("market_snapshot_id")
    if not isinstance(market_snapshot_id, str) or not market_snapshot_id.strip():
        raise ValueError("full replay parity requires one frozen market_snapshot_id")

    timestamps = []
    bar_results = []
    for index, bar in enumerate(bars):
        if not isinstance(bar, Mapping):
            raise ValueError("each replay bar must be an object")
        stamp = bar.get("timestamp")
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00")) if isinstance(stamp, str) else stamp
        if not isinstance(parsed, datetime) or parsed.tzinfo is None:
            raise ValueError("replay bar timestamps must be timezone-aware")
        if timestamps and parsed <= timestamps[-1]:
            raise ValueError("replay bars must be strictly increasing and unique")
        timestamps.append(parsed)
        components = bar.get("components")
        if not isinstance(components, Mapping):
            raise ValueError(f"replay bar {index} is missing per-domain component cases")
        result = run_combo_execution_parity({
            "binding": binding,
            "market_snapshot_id": market_snapshot_id,
            "components": components,
        })
        bar_results.append({
            "timestamp": parsed.isoformat(),
            "status": result["status"],
            "input_fingerprint": result["input_fingerprint"],
            "summary": result["summary"],
            "components": result["components"],
        })

    actual_bar_hash = _sha256([stamp.isoformat() for stamp in timestamps])
    if fingerprint["bar_sequence_hash"].lower() != actual_bar_hash:
        raise ValueError("bar_sequence_hash does not match the ordered replay bar timestamps")
    actual_component_hash = _sha256([bar["components"] for bar in bars])
    if fingerprint["bar_component_input_hash"].lower() != actual_component_hash:
        raise ValueError("bar_component_input_hash does not match the shared per-Bar decision inputs")

    price_tolerance = case.get("price_tolerance", 1e-6)
    fee_tolerance = case.get("fee_tolerance", 0.01)
    for name, value in (("price_tolerance", price_tolerance), ("fee_tolerance", fee_tolerance)):
        if (not isinstance(value, (int, float)) or isinstance(value, bool)
                or not math.isfinite(float(value)) or value < 0):
            raise ValueError(f"{name} must be a finite non-negative number")
    selection = _compare_selection_evidence(
        case.get("v1_selection_events") or [], case.get("v2_selection_events") or [],
    )
    fills = _compare_fills(
        case.get("v1_fills") or [], case.get("v2_fills") or [],
        price_tolerance=float(price_tolerance),
        fee_tolerance=float(fee_tolerance),
    )
    orders = _compare_order_lifecycle(
        case.get("v1_order_events") or [], case.get("v2_order_events") or [],
    )
    fifo_accounting = _audit_fifo_reconstruction(
        case.get("v2_fifo_reconstruction"), case.get("v2_fills") or [],
        replay_scope=replay_scope, snapshot_id=str(binding.get("snapshot_id") or ""),
    )
    ledgers = _compare_economic_ledgers(
        case.get("v1_economic_ledger") or {}, case.get("v2_economic_ledger") or {},
        fifo_accounting,
    )
    v1_review, v2_review = case.get("v1_review"), case.get("v2_review")
    if not isinstance(v1_review, Mapping) or not isinstance(v2_review, Mapping):
        review = {"status": "insufficient_data", "comparable": False}
    else:
        differences = _canonical(v1_review) != _canonical(v2_review)
        review = {
            "status": "diverged" if differences else "parity",
            "comparable": True,
            "v1_sha256": _sha256(v1_review),
            "v2_sha256": _sha256(v2_review),
            "v1": dict(v1_review),
            "v2": dict(v2_review),
        }

    statuses = (
        [item["status"] for item in bar_results]
        + [selection["status"], fills["status"], orders["status"], ledgers["status"],
           review["status"], fifo_accounting["status"], fifo_accounting.get("storage_status", "not_proven")]
    )
    overall = "parity" if statuses and set(statuses) == {"parity"} else (
        "diverged" if "diverged" in statuses else "not_proven"
    )
    return {
        "domain": "full_replay",
        "status": overall,
        "accepted": overall == "parity",
        "same_input": True,
        "input_fingerprint": dict(fingerprint),
        "input_fingerprint_sha256": _sha256(dict(fingerprint)),
        "market_snapshot_id": market_snapshot_id,
        "bar_count": len(bar_results),
        "first_bar": timestamps[0].isoformat(),
        "last_bar": timestamps[-1].isoformat(),
        "bar_decisions": bar_results,
        "orders": orders,
        "selection": selection,
        "fills": fills,
        "economic_ledger": ledgers,
        "review": review,
        "fifo_accounting": fifo_accounting,
        "summary": {
            "bar_decisions": len(bar_results),
            "selection_snapshots": selection["v1_snapshot_count"],
            "parity_bars": sum(item["status"] == "parity" for item in bar_results),
            "parity_domains": sum(status == "parity" for status in statuses),
            "total_domains": len(statuses),
            "unproven_domains": sum(status in {"insufficient_data", "not_proven"} for status in statuses),
            "diverged_domains": sum(status == "diverged" for status in statuses),
        },
        "acceptance_scope": (
            "same_input_multibar_decisions_order_lifecycle_partial_fills_economic_ledger_and_review"
        ),
        "accounting_semantics": {
            "v1": "weighted_average",
            "v2": "fifo_reconstructed_from_immutable_fill_stream",
            "fifo_reconstruction_verified": fifo_accounting["status"] == "parity",
            "fifo_lot_storage_verified": fifo_accounting.get("storage_status") == "parity",
            "lot_cost_method_equivalent": False,
            "economic_outcome_comparison_only": True,
        },
    }


__all__ = ["run_full_replay_parity"]
