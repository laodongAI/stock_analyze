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
    warmup_bars: int = 0

    def __post_init__(self) -> None:
        if not self.node_id.strip():
            raise ValueError("node_id不能为空")
        if self.version < 1:
            raise ValueError("节点版本必须大于0")
        if not self.title.strip():
            raise ValueError("节点标题不能为空")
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
