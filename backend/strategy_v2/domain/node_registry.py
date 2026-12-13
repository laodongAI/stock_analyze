"""Versioned strategy-node registry.

Nodes are trusted application code registered by the backend. User-authored
expressions can reference registered node IDs and versions only; they cannot
execute Python, import modules, or evaluate arbitrary source text.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from threading import RLock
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
                "number": lambda item: isinstance(item, (int, float)) and not isinstance(item, bool),
                "integer": lambda item: isinstance(item, int) and not isinstance(item, bool),
                "string": lambda item: isinstance(item, str),
                "boolean": lambda item: isinstance(item, bool),
                "array": lambda item: isinstance(item, (list, tuple)),
                "object": lambda item: isinstance(item, Mapping),
            }.get(expected)
            if valid is not None and not valid(value):
                raise ValueError(f"参数 {key} 类型错误，要求 {expected}")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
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
        if self.output_type not in {"boolean", "number", "integer", "string", "array", "object"}:
            raise ValueError(f"不支持的节点输出类型: {self.output_type}")
        if not isinstance(self.parameter_schema, Mapping):
            raise ValueError("parameter_schema必须是对象")
        if self.warmup_bars < 0:
            raise ValueError("warmup_bars不能小于0")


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
