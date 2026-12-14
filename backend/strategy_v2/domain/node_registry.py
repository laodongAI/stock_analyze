"""Versioned strategy-node registry.

Nodes are trusted application code registered by the backend. User-authored
expressions can reference registered node IDs and versions only; they cannot
execute Python, import modules, or evaluate arbitrary source text.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from threading import RLock
import math
from typing import Any, Callable, Mapping


@dataclass(frozen=True, slots=True)
class NodeResult:
    """A node evaluation with explicit unknown and evidence semantics."""

    value: Any = None
    matched: bool | None = None
    reason_code: str = "OK"
    reason: str = ""
    observed_at: str | None = None
    timeframe: str | None = None
    data_quality: str = "valid"
    evidence: Mapping[str, Any] = field(default_factory=dict)
    error_code: str | None = None


NodeEvaluator = Callable[[Mapping[str, Any], Mapping[str, Any]], NodeResult]


@dataclass(frozen=True, slots=True)
class NodeDefinition:
    node_id: str
    version: int
    title: str
    category: str
    parameter_schema: Mapping[str, Any]
    output_type: str
    evaluator: NodeEvaluator
    description: str = ""
    required_timeframes: tuple[str, ...] = ()
    required_features: tuple[str, ...] = ()
    feature_input_types: Mapping[str, str] = field(default_factory=dict)
    warmup_bars: int = 0
    input_units: Mapping[str, str] = field(default_factory=dict)
    output_unit: str = "boolean"
    output_minimum: float | None = None
    output_maximum: float | None = None
    missing_policy: str = "unknown"
    quality_requirements: tuple[str, ...] = ()
    pure: bool = True
    status: str = "published"
    tags: tuple[str, ...] = ()
    formula: str = ""
    examples: tuple[Mapping[str, Any], ...] = ()
    test_status: str = "not_run"

    def validate_inputs(self, features: Mapping[str, Any]) -> str | None:
        """Validate required values, units and quality metadata before evaluation."""
        metadata = features.get("__meta__", {})
        if not isinstance(metadata, Mapping):
            return "输入缺少有效的 __meta__ 数据质量元数据"
        if "completed_bar" in self.quality_requirements and metadata.get("closed_bar") is not True:
            return "输入不是已完成 Bar"
        if ("fresh_feature" in self.quality_requirements
                and not isinstance(metadata.get("feature_fresh"), Mapping)
                and metadata.get("fresh") is not True):
            return "输入特征新鲜度未确认"
        if ("warmup_complete" in self.quality_requirements
                and not isinstance(metadata.get("feature_warmup_complete"), Mapping)
                and metadata.get("warmup_complete") is not True):
            return "指标预热尚未完成"
        feature_units = metadata.get("feature_units", {})
        feature_validity = metadata.get("feature_validity", {})
        feature_fresh = metadata.get("feature_fresh", {})
        feature_warmup = metadata.get("feature_warmup_complete", {})
        if (not isinstance(feature_units, Mapping) or not isinstance(feature_validity, Mapping)
                or not isinstance(feature_fresh, Mapping) or not isinstance(feature_warmup, Mapping)):
            return "特征单位/质量元数据格式无效"
        for key in self.required_features:
            if key not in features or features[key] is None:
                return f"缺少必需特征: {key}"
            expected = self.feature_input_types.get(key)
            value = features[key]
            if expected == "number" and (not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(float(value))):
                return f"特征 {key} 不是有限数值"
            if expected == "integer" and (not isinstance(value, int) or isinstance(value, bool)):
                return f"特征 {key} 不是整数"
            if expected == "string" and not isinstance(value, str):
                return f"特征 {key} 不是字符串"
            if expected == "boolean" and not isinstance(value, bool):
                return f"特征 {key} 不是布尔值"
            if "fresh_feature" in self.quality_requirements:
                if feature_validity.get(key) is not True:
                    return f"特征 {key} 数据质量未被明确验证"
                if feature_fresh.get(key, metadata.get("fresh")) is not True:
                    return f"特征 {key} 新鲜度未被确认"
            if ("warmup_complete" in self.quality_requirements
                    and feature_warmup.get(key, metadata.get("warmup_complete")) is not True):
                return f"特征 {key} 指标预热尚未完成"
            unit = self.input_units.get(key)
            if unit and feature_units.get(key) != unit:
                return f"特征 {key} 单位不匹配，要求 {unit}"
        return None

    def validate_result(self, result: NodeResult) -> NodeResult:
        """Fail closed when trusted evaluator output violates its declared contract."""
        if not isinstance(result, NodeResult):
            raise ValueError("节点 evaluator 必须返回 NodeResult")
        if result.matched is not None and not isinstance(result.matched, bool):
            raise ValueError("NodeResult.matched 必须是 boolean 或 UNKNOWN(None)")
        if result.data_quality not in {"valid", "missing", "invalid", "stale", "degraded"}:
            raise ValueError(f"未知数据质量状态: {result.data_quality}")
        if self.output_type == "boolean":
            if result.matched is None and result.data_quality == "valid":
                raise ValueError("UNKNOWN 节点结果必须说明非 valid 的数据质量")
            return result
        value = result.value
        if value is None:
            if result.data_quality == "valid":
                raise ValueError("有效节点结果必须提供 value")
            return result
        valid = {
            "number": lambda x: isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(float(x)),
            "integer": lambda x: isinstance(x, int) and not isinstance(x, bool),
            "string": lambda x: isinstance(x, str),
            "array": lambda x: isinstance(x, (list, tuple)),
            "object": lambda x: isinstance(x, Mapping),
        }[self.output_type]
        if not valid(value):
            raise ValueError(f"节点输出值不符合声明类型 {self.output_type}")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if self.output_minimum is not None and value < self.output_minimum:
                raise ValueError("节点输出低于声明范围")
            if self.output_maximum is not None and value > self.output_maximum:
                raise ValueError("节点输出高于声明范围")
        return result

    def validate_params(self, params: Mapping[str, Any]) -> None:
        """Validate the JSON-Schema subset supported by the V2 node catalog."""
        schema = self.parameter_schema
        if schema.get("type") != "object" or not isinstance(params, Mapping):
            raise ValueError("节点参数必须是符合object schema的对象")
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        if not isinstance(properties, Mapping) or not isinstance(required, (list, tuple)):
            raise ValueError("节点参数schema格式无效")
        missing = [key for key in required if key not in params]
        if missing:
            raise ValueError(f"缺少必填参数: {', '.join(missing)}")
        if schema.get("additionalProperties", True) is False:
            unknown = sorted(set(params) - set(properties))
            if unknown:
                raise ValueError(f"不支持的参数: {', '.join(unknown)}")
        for key, value in params.items():
            rule = properties.get(key)
            if not isinstance(rule, Mapping):
                continue
            expected = rule.get("type")
            valid = {
                "number": lambda item: isinstance(item, (int, float)) and not isinstance(item, bool) and math.isfinite(float(item)),
                "integer": lambda item: isinstance(item, int) and not isinstance(item, bool),
                "string": lambda item: isinstance(item, str),
                "boolean": lambda item: isinstance(item, bool),
                "array": lambda item: isinstance(item, (list, tuple)),
                "object": lambda item: isinstance(item, Mapping),
            }.get(expected)
            if valid is not None and not valid(value):
                raise ValueError(f"参数 {key} 类型错误，要求 {expected}")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                if not math.isfinite(float(value)):
                    raise ValueError(f"参数 {key} 必须是有限数值")
                if "minimum" in rule and value < rule["minimum"]:
                    raise ValueError(f"参数 {key} 小于最小值 {rule['minimum']}")
                if "maximum" in rule and value > rule["maximum"]:
                    raise ValueError(f"参数 {key} 大于最大值 {rule['maximum']}")

    def __post_init__(self) -> None:
        if not self.node_id.strip():
            raise ValueError("node_id不能为空")
        if self.version < 1:
            raise ValueError("节点版本必须大于0")
        if not self.title.strip():
            raise ValueError("节点标题不能为空")
        if self.status not in {"draft", "published", "deprecated"}:
            raise ValueError("节点状态必须是 draft/published/deprecated")
        if self.test_status not in {"not_run", "passed", "failed"}:
            raise ValueError("test_status 必须是 not_run/passed/failed")
        if self.output_type not in {"boolean", "number", "integer", "string", "array", "object"}:
            raise ValueError(f"不支持的节点输出类型: {self.output_type}")
        if not isinstance(self.parameter_schema, Mapping):
            raise ValueError("parameter_schema必须是对象")
        if self.warmup_bars < 0:
            raise ValueError("warmup_bars不能小于0")
        if self.missing_policy not in {"unknown", "block", "error"}:
            raise ValueError("missing_policy 必须是 unknown/block/error")
        if not self.output_unit:
            raise ValueError("output_unit 不能为空")
        if self.output_minimum is not None and self.output_maximum is not None and self.output_minimum > self.output_maximum:
            raise ValueError("节点输出范围上下界无效")
        if set(self.input_units) - set(self.required_features):
            raise ValueError("input_units 只能声明 required_features 中的输入")


class NodeRegistry:
    """Thread-safe registry keyed by immutable (node_id, version)."""

    def __init__(self) -> None:
        self._definitions: dict[tuple[str, int], NodeDefinition] = {}
        self._lock = RLock()

    def register(self, definition: NodeDefinition) -> None:
        key = (definition.node_id, definition.version)
        with self._lock:
            if key in self._definitions:
                raise ValueError(f"节点版本已注册: {definition.node_id}@{definition.version}")
            self._definitions[key] = definition

    def get(self, node_id: str, version: int) -> NodeDefinition:
        with self._lock:
            try:
                return self._definitions[(node_id, version)]
            except KeyError as exc:
                raise KeyError(f"未注册节点: {node_id}@{version}") from exc

    def list_definitions(self, category: str | None = None) -> tuple[NodeDefinition, ...]:
        with self._lock:
            values = tuple(self._definitions.values())
        if category is not None:
            values = tuple(item for item in values if item.category == category)
        return tuple(sorted(values, key=lambda item: (item.category, item.node_id, item.version)))
