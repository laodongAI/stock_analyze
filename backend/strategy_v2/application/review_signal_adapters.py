"""Versioned, semantically isolated adapters for V2 decisions and V1 indicators.

V2 expression truth is tri-state and is never coerced into legacy indicator booleans.
The V1 compatibility adapter is explicit, read-only, and delegates only to the
pinned V1 rule implementation when a complete legacy feature frame is supplied.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Any, Mapping

import numpy as np
import pandas as pd


class ReviewSignalAdapterError(ValueError):
    """Signal evidence is incomplete, ambiguous, or semantically incompatible."""


@dataclass(frozen=True, slots=True)
class AdaptedReviewSignals:
    adapter_id: str
    adapter_version: str
    semantics: str
    signals: Mapping[str, np.ndarray]
    requirement_notes: Mapping[int, Mapping[str, tuple[list[str], list[str]]]]
    metadata: Mapping[str, Any]


class V2NativeReviewSignalAdapter:
    """Preserve native expression truth/reasons as tri-state decision evidence."""

    adapter_id = "v2-native-expression-truth"
    version = "1.0.0"
    semantics = "v2_expression_truth"

    def adapt(self, decision_evidence: Mapping[str, Any]) -> dict[str, Any]:
        native = decision_evidence.get("v2_native_decision")
        if not isinstance(native, Mapping) or native.get("semantics") != self.semantics:
            raise ReviewSignalAdapterError("缺少明确标记的 V2 原生决策证据")
        truth = native.get("truth")
        reasons = native.get("reasons")
        if not isinstance(truth, Mapping) or not isinstance(reasons, Mapping):
            raise ReviewSignalAdapterError("V2 原生 truth/reasons 必须是对象")
        required = {"selection", "buy", "sell", "risk"}
        if set(truth) != required or any(value not in {"true", "false", "unknown"} for value in truth.values()):
            raise ReviewSignalAdapterError("V2 原生策略 truth 必须完整保留 TRUE/FALSE/UNKNOWN")
        bindings = decision_evidence.get("strategy_bindings")
        if not isinstance(bindings, Mapping) or set(bindings) != required:
            raise ReviewSignalAdapterError("V2 原生决策缺少四类策略版本绑定")
        for kind, binding in bindings.items():
            if (
                not isinstance(binding, Mapping) or not binding.get("asset_id")
                or not isinstance(binding.get("version"), int)
                or isinstance(binding.get("version"), bool) or binding["version"] < 1
                or not isinstance(binding.get("content_hash"), str)
                or not binding.get("content_hash", "").strip()
            ):
                raise ReviewSignalAdapterError(f"{kind} 策略版本绑定缺少 asset_id/version/content_hash")
        return {
            "adapter_id": self.adapter_id,
            "adapter_version": self.version,
            "semantics": self.semantics,
            "signal_schema_version": 1,
            "signal": native.get("signal"),
            "reason_code": native.get("reason_code"),
            "reason": native.get("reason"),
            "truth": {key: truth[key] for key in sorted(required)},
            "reasons": {key: reasons.get(key) for key in sorted(required)},
            "strategy_bindings": {key: dict(bindings[key]) for key in sorted(required)},
            "position_quantity_before_decision": native.get("position_quantity_before_decision"),
        }


class V1IndicatorReviewSignalAdapter:
    """Generate legacy indicator booleans only from an explicit complete V1 frame."""

    adapter_id = "v1-strategy-set-indicator-rules"
    version = "1.0.0"
    semantics = "v1_indicator_rule_signals"

    def adapt(
        self,
        frame: pd.DataFrame,
        *,
        rule_params: Mapping[str, Any] | None = None,
    ) -> AdaptedReviewSignals:
        if not isinstance(frame, pd.DataFrame) or frame.empty:
            raise ReviewSignalAdapterError("V1 指标适配需要非空历史特征 DataFrame")
        from stock_analysis import strategy_set_rules as rules

        params = rules.RuleParams.from_dict(dict(rule_params or {}))
        params.validate()
        signals = rules.rule_signals(frame.reset_index(drop=True), params)
        required = {
            "kdj_at_bottom", "t1", "time_ok", "gate_ok",
            "kdj_top_turn", "macd_green", "break_prev_low",
        }
        missing = sorted(required - set(signals))
        if missing:
            raise ReviewSignalAdapterError(f"V1 rule engine 缺少必要信号: {missing}")
        normalized: dict[str, np.ndarray] = {}
        for key, values in signals.items():
            array = np.asarray(values)
            if array.shape != (len(frame),):
                raise ReviewSignalAdapterError(f"V1 信号 {key} 与市场帧长度不一致")
            normalized[key] = array.astype(bool, copy=True)
        notes: dict[int, dict[str, tuple[list[str], list[str]]]] = {}
        clean_frame = frame.reset_index(drop=True)
        for index in range(len(clean_frame)):
            notes[index] = {
                stage: rules.requirement_notes(params, stage, normalized, index, clean_frame)
                for stage in ("t1", "t2", "t3", "sell")
            }
        params_json = json.dumps(
            params.to_dict(), ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        )
        metadata = {
            "adapter_id": self.adapter_id,
            "adapter_version": self.version,
            "semantics": self.semantics,
            "signal_schema_version": 1,
            "rule_engine_version": params.engine,
            "rule_parameters_sha256": hashlib.sha256(params_json.encode("utf-8")).hexdigest(),
            "signal_count": len(normalized),
            "row_count": len(clean_frame),
            "future_data": False,
            "read_only": True,
        }
        return AdaptedReviewSignals(
            adapter_id=self.adapter_id,
            adapter_version=self.version,
            semantics=self.semantics,
            signals=normalized,
            requirement_notes=notes,
            metadata=metadata,
        )
