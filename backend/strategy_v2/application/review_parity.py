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
        def identity(item: Any) -> str | None:
            if not isinstance(item, Mapping):
                return None
            for key in ("trade_id", "episode_id", "finding_id"):
                if item.get(key) is not None:
                    return f"{key}={item[key]}"
            composite = tuple(item.get(key) for key in (
                "code", "day", "at", "entry_at", "exit_at", "status_key",
            ))
            if item.get("code") is not None and any(value is not None for value in composite[1:]):
                return "key=" + "|".join("" if value is None else str(value) for value in composite)
            return None

        left_keys = [identity(item) for item in left]
        right_keys = [identity(item) for item in right]
        keyed = (
            all(key is not None for key in left_keys + right_keys)
            and len(set(left_keys)) == len(left_keys)
            and len(set(right_keys)) == len(right_keys)
        )
        if keyed:
            left_map = dict(zip(left_keys, left))
            right_map = dict(zip(right_keys, right))
            for key in sorted(set(left_map) | set(right_map)):
                child = f"{path}[{key}]"
                if key not in left_map:
                    changes.append({"path": child, "kind": "v2_only", "v1": None, "v2": right_map[key]})
                elif key not in right_map:
                    changes.append({"path": child, "kind": "v1_only", "v1": left_map[key], "v2": None})
                else:
                    _diff(left_map[key], right_map[key], child, changes)
        else:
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
        # Preserve both complete oracle outputs so reviewers can compare the
        # legacy report and V2 port, not merely inspect hashes/difference snippets.
        "outputs": {
            metric: {
                "v1": v1_outputs[metric],
                "v2": v2_outputs[metric],
            }
            for metric in ("losses", "missed_buys", "missed_sells")
        },
        "summary": {
            "equal_metrics": sum(item["equal"] for item in metrics.values()),
            "total_metrics": len(metrics),
            "difference_count": sum(item["difference_count"] for item in metrics.values()),
        },
    }


class ReviewParityRunner:
    """Execute V1 oracle and V2 port on exactly the same legacy history inputs.

    This is a migration-validation harness, not the V2-native review path. The
    V1 indicator adapter is explicit and versioned; native V2 truth is never
    converted into legacy indicator booleans.
    """

    def run(
        self,
        *,
        legacy_data: Mapping[str, Any],
        strategy_set: Any,
        trades: list[dict[str, Any]],
        events: list[dict[str, Any]],
    ) -> dict[str, Any]:
        from backend.strategy_v2.application.review_calculators import (
            LossReviewSettings, MissedBuySettings, MissedSellSettings,
            ReviewCodeData, classify_losses, detect_missed_buys, detect_missed_sells,
        )
        from backend.strategy_v2.application.review_signal_adapters import V1IndicatorReviewSignalAdapter
        from stock_analysis import strategy_set_review as v1_review
        from stock_analysis import strategy_set_rules as v1_rules

        if not legacy_data or strategy_set is None:
            raise ValueError("legacy history and a frozen V1 strategy set are required")
        params = strategy_set.rules
        adapted: dict[str, ReviewCodeData] = {}
        for code, legacy_item in sorted(legacy_data.items()):
            frame = legacy_item.frame.reset_index(drop=True)
            bundle = V1IndicatorReviewSignalAdapter().adapt(frame, rule_params=params.to_dict())
            notes_by_stage: dict[str, dict[int, tuple[list[str], list[str]]]] = {}
            for index, notes in bundle.requirement_notes.items():
                for stage, pair in notes.items():
                    notes_by_stage.setdefault(stage, {})[index] = pair
            adapted[str(code)] = ReviewCodeData(
                code=str(code), name=str(legacy_item.name), frame=frame,
                signals=bundle.signals, requirement_notes=notes_by_stage,
            )

        buy_settings = MissedBuySettings(
            last_entry_minute=v1_rules._hhmm_to_minutes(params.last_entry),
            order_valid_minutes=int(strategy_set.account.order_valid_minutes),
            required_keys=v1_rules._required_keys(params, "t1"),
            condition_labels=v1_rules._LABELS,
        )
        sell_settings = MissedSellSettings(
            require_break_prev_low=params.require_break_prev_low,
            condition_labels=v1_rules._LABELS,
        )
        v1_outputs = {
            "losses": v1_review.classify_losses(legacy_data, strategy_set, trades),
            "missed_buys": v1_review.detect_missed_buys(legacy_data, strategy_set, trades, events),
            "missed_sells": v1_review.detect_missed_sells(legacy_data, strategy_set, trades),
        }
        v2_outputs = {
            "losses": classify_losses(
                adapted, LossReviewSettings(
                    entry_style=params.entry_style, vol_ratio_min=params.vol_ratio_min,
                ), trades,
            ),
            "missed_buys": detect_missed_buys(
                adapted, buy_settings, trades, events,
            ),
            "missed_sells": detect_missed_sells(
                adapted, sell_settings, trades,
            ),
        }

        def normalize(value: Any) -> Any:
            if value is None or isinstance(value, (str, int, float, bool)):
                return value
            if hasattr(value, "tolist"):
                return normalize(value.tolist())
            if hasattr(value, "item"):
                return normalize(value.item())
            if hasattr(value, "isoformat"):
                return value.isoformat()
            if isinstance(value, Mapping):
                return {str(key): normalize(item) for key, item in value.items()}
            if isinstance(value, (list, tuple)):
                return [normalize(item) for item in value]
            raise TypeError(f"unsupported parity input value: {type(value).__name__}")

        market_payload = {
            str(code): item.frame.to_json(
                orient="records", date_format="iso", double_precision=15,
            )
            for code, item in sorted(legacy_data.items())
        }
        params_payload = params.to_dict()
        fingerprints = {
            "market_snapshot_hash": hashlib.sha256(_canonical(market_payload).encode()).hexdigest(),
            "strategy_parameters_hash": hashlib.sha256(_canonical(params_payload).encode()).hexdigest(),
            "trade_input_hash": hashlib.sha256(_canonical(normalize(trades)).encode()).hexdigest(),
            "event_input_hash": hashlib.sha256(_canonical(normalize(events)).encode()).hexdigest(),
        }
        report = build_parity_report(
            v1_outputs={key: normalize(value) for key, value in v1_outputs.items()},
            v2_outputs={key: normalize(value) for key, value in v2_outputs.items()},
            input_fingerprint=fingerprints,
        )
        report["execution"] = {
            "runner": "ReviewParityRunner",
            "v1_oracle": "stock_analysis.strategy_set_review",
            "v2_calculators": "backend.strategy_v2.application.review_calculators",
            "signal_adapter": {
                "adapter_id": V1IndicatorReviewSignalAdapter.adapter_id,
                "adapter_version": V1IndicatorReviewSignalAdapter.version,
                "semantics": V1IndicatorReviewSignalAdapter.semantics,
            },
            "native_v2_truth_used_as_legacy_signal": False,
            "code_count": len(legacy_data),
            "trade_count": len(trades),
            "event_count": len(events),
        }
        return report
