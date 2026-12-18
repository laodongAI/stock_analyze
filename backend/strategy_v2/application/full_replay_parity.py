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


def _compare_economic_ledgers(v1: Mapping[str, Any], v2: Mapping[str, Any]) -> dict[str, Any]:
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
            "fifo_reconstruction_verified": fifo_accounting["status"] == "parity",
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
    """Verify FIFO lot allocations against every immutable V2 fill identity."""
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
    buy_fills: dict[str, int] = {}
    sell_fills: dict[str, int] = {}
    for fill in fills:
        if not isinstance(fill, Mapping):
            return {"status": "insufficient_data", "comparable": False,
                    "reason": "V2 fill evidence contains a non-object row."}
        fill_id = fill.get("fill_id")
        quantity = fill.get("quantity")
        side = str(fill.get("side") or "").upper()
        if not isinstance(fill_id, str) or not fill_id.strip():
            return {"status": "insufficient_data", "comparable": False,
                    "reason": "V2 FIFO verification requires a stable fill_id on every fill."}
        if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0:
            return {"status": "insufficient_data", "comparable": False,
                    "reason": "V2 FIFO verification requires positive integer fill quantities."}
        target = buy_fills if side == "BUY" else sell_fills if side == "SELL" else None
        if target is None or fill_id in buy_fills or fill_id in sell_fills:
            return {"status": "insufficient_data", "comparable": False,
                    "reason": "V2 fill side or fill identity is invalid/duplicated."}
        target[fill_id] = quantity
    if not buy_fills or not sell_fills:
        return {"status": "insufficient_data", "comparable": False,
                "reason": "FIFO parity requires both entry and exit fills."}
    consumed_entries: dict[str, int] = defaultdict(int)
    consumed_exits: dict[str, int] = defaultdict(int)
    for lot in closed:
        if not isinstance(lot, Mapping):
            return {"status": "insufficient_data", "comparable": False,
                    "reason": "Closed FIFO lot evidence contains a non-object row."}
        entry_id, exit_id, quantity = lot.get("entry_fill_id"), lot.get("exit_fill_id"), lot.get("quantity")
        if (
            entry_id not in buy_fills or exit_id not in sell_fills
            or not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0
            or lot.get("run_id") != expected_run or lot.get("snapshot_id") != snapshot_id
            or lot.get("timeframe") != expected_timeframe
        ):
            return {"status": "insufficient_data", "comparable": False,
                    "reason": "Closed FIFO lot has invalid fill lineage, quantity, or run binding."}
        consumed_entries[str(entry_id)] += quantity
        consumed_exits[str(exit_id)] += quantity
    for lot in opened:
        if not isinstance(lot, Mapping):
            return {"status": "insufficient_data", "comparable": False,
                    "reason": "Open FIFO lot evidence contains a non-object row."}
        entry_id, quantity = lot.get("entry_fill_id"), lot.get("remaining_quantity")
        if (
            entry_id not in buy_fills
            or not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0
            or lot.get("run_id") != expected_run or lot.get("snapshot_id") != snapshot_id
            or lot.get("timeframe") != expected_timeframe
        ):
            return {"status": "insufficient_data", "comparable": False,
                    "reason": "Open FIFO lot has invalid entry lineage, quantity, or run binding."}
        consumed_entries[str(entry_id)] += quantity
    if consumed_entries != buy_fills or consumed_exits != sell_fills:
        return {"status": "diverged", "comparable": True,
                "reason": "FIFO lot allocations do not reconcile exactly to V2 entry/exit fills.",
                "entry_fill_differences": {
                    key: {"fill": buy_fills.get(key, 0), "lots": consumed_entries.get(key, 0)}
                    for key in set(buy_fills) | set(consumed_entries)
                    if buy_fills.get(key, 0) != consumed_entries.get(key, 0)
                },
                "exit_fill_differences": {
                    key: {"fill": sell_fills.get(key, 0), "lots": consumed_exits.get(key, 0)}
                    for key in set(sell_fills) | set(consumed_exits)
                    if sell_fills.get(key, 0) != consumed_exits.get(key, 0)
                }}
    expected_summary = {
        "buy_quantity": sum(buy_fills.values()),
        "sell_quantity": sum(sell_fills.values()),
        "closed_quantity": sum(item["quantity"] for item in closed),
        "open_quantity": sum(item["remaining_quantity"] for item in opened),
        "closed_trade_lots": len(closed),
        "open_lots": len(opened),
    }
    summary_differences = {
        key: {"expected": value, "actual": summary.get(key)}
        for key, value in expected_summary.items() if summary.get(key) != value
    }
    if summary_differences:
        return {"status": "diverged", "comparable": True,
                "reason": "FIFO reconstruction summary does not reconcile to its lot rows.",
                "summary_differences": summary_differences}
    return {
        "status": "parity", "comparable": True, "method": "FIFO",
        "run_id": expected_run, "snapshot_id": snapshot_id,
        "timeframe": expected_timeframe,
        "entry_fill_count": len(buy_fills), "exit_fill_count": len(sell_fills),
        "closed_lot_count": len(closed), "open_lot_count": len(opened),
        "buy_quantity": expected_summary["buy_quantity"],
        "sell_quantity": expected_summary["sell_quantity"],
        "closed_quantity": expected_summary["closed_quantity"],
        "open_quantity": expected_summary["open_quantity"],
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
    ledgers = _compare_economic_ledgers(
        case.get("v1_economic_ledger") or {}, case.get("v2_economic_ledger") or {},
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

    fifo_accounting = _audit_fifo_reconstruction(
        case.get("v2_fifo_reconstruction"), case.get("v2_fills") or [],
        replay_scope=replay_scope, snapshot_id=str(binding.get("snapshot_id") or ""),
    )
    statuses = (
        [item["status"] for item in bar_results]
        + [selection["status"], fills["status"], orders["status"], ledgers["status"],
           review["status"], fifo_accounting["status"]]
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
            "unproven_domains": sum(status == "insufficient_data" for status in statuses),
            "diverged_domains": sum(status == "diverged" for status in statuses),
        },
        "acceptance_scope": (
            "same_input_multibar_decisions_order_lifecycle_partial_fills_economic_ledger_and_review"
        ),
        "accounting_semantics": {
            "v1": "weighted_average",
            "v2": "weighted_average_current_paper_account_repository",
            "fifo_lot_storage_verified": False,
            "lot_cost_method_equivalent": False,
            "economic_outcome_comparison_only": True,
        },
    }


__all__ = ["run_full_replay_parity"]
