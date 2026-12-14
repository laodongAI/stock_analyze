"""Deterministic, same-input V1/V2 review parity reports."""
from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _diff(left: Any, right: Any, path: str = "$", output: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    changes = output if output is not None else []
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        for key in sorted(set(left) | set(right), key=str):
            child = f"{path}.{key}"
            if key not in left:
                changes.append({"path": child, "kind": "v2_only", "v1": None, "v2": right[key]})
            elif key not in right:
                changes.append({"path": child, "kind": "v1_only", "v1": left[key], "v2": None})
            else:
                _diff(left[key], right[key], child, changes)
    elif isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)):
        if len(left) != len(right):
            changes.append({"path": f"{path}.length", "kind": "length", "v1": len(left), "v2": len(right)})
        for index, (before, after) in enumerate(zip(left, right)):
            _diff(before, after, f"{path}[{index}]", changes)
    elif left != right:
        changes.append({"path": path, "kind": "value", "v1": left, "v2": right})
    return changes


def build_parity_report(
    *,
    v1_outputs: Mapping[str, Mapping[str, Any]],
    v2_outputs: Mapping[str, Mapping[str, Any]],
    input_fingerprint: Mapping[str, str],
    max_differences: int = 500,
) -> dict[str, Any]:
    """Compare all three metric payloads only after identical-input provenance is proven."""
    required = {
        "market_snapshot_hash", "strategy_parameters_hash",
        "trade_input_hash", "event_input_hash",
    }
    missing = sorted(key for key in required if not input_fingerprint.get(key))
    if missing:
        raise ValueError(f"parity comparison requires shared input fingerprints: {missing}")
    if set(v1_outputs) != {"losses", "missed_buys", "missed_sells"}:
        raise ValueError("V1 outputs must contain losses, missed_buys and missed_sells")
    if set(v2_outputs) != set(v1_outputs):
        raise ValueError("V1/V2 metric families do not match")
    if not isinstance(max_differences, int) or isinstance(max_differences, bool) or max_differences < 1:
        raise ValueError("max_differences must be a positive integer")

    metrics: dict[str, Any] = {}
    for metric in ("losses", "missed_buys", "missed_sells"):
        v1_json, v2_json = _canonical(v1_outputs[metric]), _canonical(v2_outputs[metric])
        differences = _diff(v1_outputs[metric], v2_outputs[metric])
        metrics[metric] = {
            "equal": not differences,
            "v1_sha256": hashlib.sha256(v1_json.encode("utf-8")).hexdigest(),
            "v2_sha256": hashlib.sha256(v2_json.encode("utf-8")).hexdigest(),
            "difference_count": len(differences),
            "differences": differences[:max_differences],
            "differences_truncated": len(differences) > max_differences,
        }
    equal = all(item["equal"] for item in metrics.values())
    fingerprint_json = _canonical(dict(input_fingerprint))
    return {
        "status": "parity" if equal else "diverged",
        "same_input": True,
        "input_fingerprint": dict(input_fingerprint),
        "input_fingerprint_sha256": hashlib.sha256(fingerprint_json.encode("utf-8")).hexdigest(),
        "metrics": metrics,
        "summary": {
            "equal_metrics": sum(item["equal"] for item in metrics.values()),
            "total_metrics": len(metrics),
            "difference_count": sum(item["difference_count"] for item in metrics.values()),
        },
    }
