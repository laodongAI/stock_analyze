"""Initial, deterministic indicator nodes backed by completed-bar features.

Indicator calculation stays in the market/feature adapter. These evaluators only
apply versioned decision semantics to a point-in-time feature snapshot.
"""
from __future__ import annotations

from typing import Any, Mapping

from .node_registry import NodeDefinition, NodeRegistry, NodeResult


def _threshold_node(
    *, feature_key: str, title: str, category: str, comparison: str, default_threshold: float,
    timeframes: tuple[str, ...] = ("5m", "15m", "30m"),
) -> NodeDefinition:
    def evaluate(features: Mapping[str, Any], params: Mapping[str, Any]) -> NodeResult:
        raw = features.get(feature_key)
        threshold = params.get("threshold", default_threshold)
        if raw is None:
            return NodeResult(
                matched=None, reason_code="INPUT_MISSING", reason=f"缺少特征: {feature_key}",
                data_quality="missing", evidence={"feature": feature_key},
            )
        try:
            actual, expected = float(raw), float(threshold)
        except (TypeError, ValueError):
            return NodeResult(
                matched=None, reason_code="INPUT_INVALID", reason=f"特征或阈值不是数值: {feature_key}",
                data_quality="invalid", evidence={"actual": raw, "threshold": threshold},
            )
        matched = actual > expected if comparison == "GT" else actual < expected
        return NodeResult(
            value=actual, matched=matched, reason_code="MATCH" if matched else "NOT_MATCH",
            reason=f"{feature_key}={actual:g} {'>' if comparison == 'GT' else '<'} {expected:g}",
            observed_at=str(features.get("bar_timestamp") or "") or None,
            timeframe=str(features.get("timeframe") or "") or None,
            evidence={"feature": feature_key, "actual": actual, "threshold": expected},
        )

    return NodeDefinition(
        node_id=f"indicator.{feature_key}.{comparison.lower()}",
        version=1,
        title=title,
        category=category,
        parameter_schema={
            "type": "object",
            "properties": {"threshold": {"type": "number", "default": default_threshold}},
            "additionalProperties": False,
        },
        output_type="boolean",
        evaluator=evaluate,
        description=f"对已完成K线特征 {feature_key} 执行 {comparison} 比较。",
        required_timeframes=timeframes,
        required_features=(feature_key,),
        feature_input_types={feature_key: "number"},
        input_units={feature_key: {"macd_hist": "price", "kdj_j": "index", "volume_ratio": "ratio", "stock_bond_relative_strength": "ratio"}[feature_key]},
        output_unit="boolean",
        missing_policy="unknown",
        quality_requirements=("completed_bar", "fresh_feature"),
        pure=True,
        status="published",
        tags=("技术指标", "条件节点"),
        formula=f"{feature_key} {comparison} threshold",
        examples=({"features": {feature_key: default_threshold + (0.1 if comparison == "GT" else -0.1)}, "params": {"threshold": default_threshold}},),
    )


def build_builtin_registry() -> NodeRegistry:
    registry = NodeRegistry()
    definitions = (
        _threshold_node(
            feature_key="macd_hist", title="MACD柱体大于阈值", category="momentum",
            comparison="GT", default_threshold=0.0,
        ),
        _threshold_node(
            feature_key="kdj_j", title="KDJ-J低于阈值", category="momentum",
            comparison="LT", default_threshold=20.0,
        ),
        _threshold_node(
            feature_key="volume_ratio", title="成交量比大于阈值", category="volume",
            comparison="GT", default_threshold=1.5,
        ),
        _threshold_node(
            feature_key="stock_bond_relative_strength", title="正股相对强度大于阈值",
            category="stock_linkage", comparison="GT", default_threshold=0.0,
        ),
    )
    for definition in definitions:
        registry.register(definition)
    return registry


BUILTIN_NODE_REGISTRY = build_builtin_registry()
