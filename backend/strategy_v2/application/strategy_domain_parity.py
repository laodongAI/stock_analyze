"""Shared same-input parity harness for the seven V1/V2 strategy domains."""
from __future__ import annotations

import copy
import hashlib
import json
import math
from collections.abc import Mapping
from datetime import date, datetime
from typing import Any, Callable

import numpy as np
import pandas as pd


STRATEGY_PARITY_DOMAINS = (
    "selection", "buy", "sell", "risk", "combo", "execution", "review",
)


def _normalize(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        if math.isfinite(value):
            return value
        return {"__non_finite_float__": str(value)}
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, pd.DataFrame):
        return _normalize(value.to_dict(orient="records"))
    if isinstance(value, pd.Series):
        return _normalize(value.tolist())
    if isinstance(value, Mapping):
        return {str(key): _normalize(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize(item) for item in value]
    if isinstance(value, np.ndarray):
        return _normalize(value.tolist())
    if isinstance(value, np.generic):
        return _normalize(value.item())
    if hasattr(value, "as_dict") and callable(value.as_dict):
        return _normalize(value.as_dict())
    if hasattr(value, "to_dict") and callable(value.to_dict):
        return _normalize(value.to_dict())
    raise TypeError(f"unsupported parity value: {type(value).__name__}")


def _canonical(value: Any) -> str:
    return json.dumps(
        _normalize(value), ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )


def _diff(left: Any, right: Any, path: str = "$") -> list[dict[str, Any]]:
    differences: list[dict[str, Any]] = []
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        for key in sorted(set(left) | set(right), key=str):
            child = f"{path}.{key}"
            if key not in left:
                differences.append({"path": child, "kind": "v2_only", "v1": None, "v2": right[key]})
            elif key not in right:
                differences.append({"path": child, "kind": "v1_only", "v1": left[key], "v2": None})
            else:
                differences.extend(_diff(left[key], right[key], child))
    elif isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            differences.append({
                "path": f"{path}.length", "kind": "length",
                "v1": len(left), "v2": len(right),
            })
        for index, (v1_item, v2_item) in enumerate(zip(left, right)):
            differences.extend(_diff(v1_item, v2_item, f"{path}[{index}]"))
    elif left != right:
        differences.append({"path": path, "kind": "value", "v1": left, "v2": right})
    return differences


def compare_strategy_domain(
    domain: str, *, inputs: Any,
    v1_runner: Callable[[Any], Any], v2_runner: Callable[[Any], Any],
    max_differences: int = 500,
) -> dict[str, Any]:
    """Run both adapters on isolated copies of one frozen input and compare outputs."""
    if domain not in STRATEGY_PARITY_DOMAINS:
        raise ValueError(f"unsupported strategy parity domain: {domain}")
    if not callable(v1_runner) or not callable(v2_runner):
        raise ValueError("both V1 and V2 parity runners are required")
    if not isinstance(max_differences, int) or isinstance(max_differences, bool) or max_differences < 1:
        raise ValueError("max_differences must be a positive integer")

    input_payload = _canonical(inputs)
    input_hash = hashlib.sha256(input_payload.encode("utf-8")).hexdigest()
    outputs: dict[str, Any] = {}
    errors: dict[str, dict[str, str]] = {}
    for label, runner in (("v1", v1_runner), ("v2", v2_runner)):
        try:
            outputs[label] = _normalize(runner(copy.deepcopy(inputs)))
        except Exception as exc:  # parity evidence must retain which oracle failed
            errors[label] = {"type": type(exc).__name__, "message": str(exc)}

    if errors:
        return {
            "domain": domain, "status": "execution_error", "same_input": True,
            "input_sha256": input_hash, "errors": errors,
            "outputs": outputs, "difference_count": None, "differences": [],
        }

    differences = _diff(outputs["v1"], outputs["v2"])
    return {
        "domain": domain, "status": "parity" if not differences else "diverged",
        "same_input": True, "input_sha256": input_hash,
        "outputs": outputs, "difference_count": len(differences),
        "differences": differences[:max_differences],
        "differences_truncated": len(differences) > max_differences,
    }


def build_strategy_parity_matrix(
    cases: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Run supplied domains and explicitly leave every missing domain unproven."""
    unknown = sorted(set(cases) - set(STRATEGY_PARITY_DOMAINS))
    if unknown:
        raise ValueError(f"unknown strategy parity domains: {unknown}")
    results = {}
    for domain in STRATEGY_PARITY_DOMAINS:
        case = cases.get(domain)
        if case is None:
            results[domain] = {
                "domain": domain, "status": "not_run", "same_input": False,
                "reason": "No V1/V2 same-input runner has been registered.",
            }
            continue
        results[domain] = compare_strategy_domain(
            domain, inputs=case["inputs"],
            v1_runner=case["v1_runner"], v2_runner=case["v2_runner"],
            max_differences=case.get("max_differences", 500),
        )
    statuses = {item["status"] for item in results.values()}
    overall = (
        "parity" if statuses == {"parity"} else
        "execution_error" if "execution_error" in statuses else
        "diverged" if "diverged" in statuses else
        "not_proven"
    )
    return {
        "status": overall, "accepted": overall == "parity",
        "domains": results,
        "summary": {
            "total": len(STRATEGY_PARITY_DOMAINS),
            "parity": sum(x["status"] == "parity" for x in results.values()),
            "diverged": sum(x["status"] == "diverged" for x in results.values()),
            "execution_error": sum(x["status"] == "execution_error" for x in results.values()),
            "not_run": sum(x["status"] == "not_run" for x in results.values()),
        },
    }
