"""Safe, typed expression AST evaluator with three-valued boolean semantics."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping, Sequence

from .node_registry import NodeRegistry, NodeResult


class TruthValue(str, Enum):
    TRUE = "true"
    FALSE = "false"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class EvaluationContext:
    """Immutable inputs captured for one completed-bar decision."""

    features: Mapping[str, Any] = field(default_factory=dict)
    node_results: Mapping[str, NodeResult] = field(default_factory=dict)
    as_of: str | None = None
    timeframe: str | None = None


@dataclass(frozen=True, slots=True)
class EvaluationResult:
    truth: TruthValue
    value: Any = None
    reason: str = ""
    children: tuple["EvaluationResult", ...] = ()

    @property
    def matched(self) -> bool | None:
        if self.truth is TruthValue.UNKNOWN:
            return None
        return self.truth is TruthValue.TRUE


class ExpressionError(ValueError):
    """Invalid or unsafe strategy expression."""


_ALLOWED_OPERATORS = {
    "AND", "OR", "NOT", "IN", "NOT_IN",
    "EQ", "NE", "GT", "GTE", "LT", "LTE", "BETWEEN",
}


class ExpressionEvaluator:
    """Evaluate bounded JSON-like ASTs without eval/exec or dynamic imports."""

    def __init__(self, registry: NodeRegistry | None = None, *, max_depth: int = 16, max_nodes: int = 128) -> None:
        self.registry = registry
        self.max_depth = max_depth
        self.max_nodes = max_nodes

    def evaluate(self, expression: Mapping[str, Any], context: EvaluationContext) -> EvaluationResult:
        budget = [0]
        return self._evaluate(expression, context, depth=0, budget=budget)

    def _evaluate(
        self, expr: Mapping[str, Any], context: EvaluationContext, *, depth: int, budget: list[int]
    ) -> EvaluationResult:
        if not isinstance(expr, Mapping):
            raise ExpressionError("表达式节点必须是对象")
        budget[0] += 1
        if budget[0] > self.max_nodes:
            raise ExpressionError(f"表达式节点数量超过限制({self.max_nodes})")
        if depth > self.max_depth:
            raise ExpressionError(f"表达式嵌套深度超过限制({self.max_depth})")

        kind = expr.get("type")
        if kind == "literal":
            value = expr.get("value")
            return EvaluationResult(_truth(value), value=value)
        if kind == "feature":
            key = expr.get("key")
            if not isinstance(key, str) or not key:
                raise ExpressionError("feature.key必须是非空字符串")
            if key not in context.features or context.features[key] is None:
                return EvaluationResult(TruthValue.UNKNOWN, reason=f"特征不可用: {key}")
            value = context.features[key]
            return EvaluationResult(_truth(value), value=value)
        if kind == "node":
            node_id, version = expr.get("node_id"), expr.get("version")
            if self.registry is None:
                raise ExpressionError("当前 evaluator 未配置节点注册中心")
            if not isinstance(node_id, str) or not isinstance(version, int) or isinstance(version, bool):
                raise ExpressionError("node表达式必须提供node_id和整数version")
            definition = self.registry.get(node_id, version)
            if definition.status != "published":
                return EvaluationResult(TruthValue.UNKNOWN, reason=f"节点状态不允许执行: {definition.status}")
            params = expr.get("params", {})
            if not isinstance(params, Mapping):
                raise ExpressionError("node.params必须是对象")
            try:
                definition.validate_params(params)
            except ValueError as exc:
                raise ExpressionError(str(exc)) from exc
            input_issue = definition.validate_inputs(context.features)
            if input_issue is not None:
                return EvaluationResult(TruthValue.UNKNOWN, reason=f"节点输入契约失败: {input_issue}")
            result = definition.evaluator(context.features, params)
            try:
                result = definition.validate_result(result)
            except (TypeError, ValueError) as exc:
                return EvaluationResult(TruthValue.UNKNOWN, reason=f"节点输出契约失败: {exc}")
            if result.data_quality != "valid":
                return EvaluationResult(TruthValue.UNKNOWN, result.value, result.reason or result.reason_code, ())
            if definition.output_type == "boolean":
                if result.matched is None:
                    return EvaluationResult(TruthValue.UNKNOWN, result.value, result.reason or result.reason_code, ())
                return EvaluationResult(
                    TruthValue.TRUE if result.matched else TruthValue.FALSE,
                    result.value,
                    result.reason or result.reason_code,
                )
            value = result.value
            valid_output = {
                "number": lambda item: isinstance(item, (int, float)) and not isinstance(item, bool),
                "integer": lambda item: isinstance(item, int) and not isinstance(item, bool),
                "string": lambda item: isinstance(item, str),
                "array": lambda item: isinstance(item, (list, tuple)),
                "object": lambda item: isinstance(item, Mapping),
            }.get(definition.output_type, lambda item: False)
            if value is None or not valid_output(value):
                return EvaluationResult(
                    TruthValue.UNKNOWN, value,
                    f"节点输出类型不符合契约: {definition.output_type}",
                )
            return EvaluationResult(_truth(value), value, result.reason or result.reason_code)
        if kind != "operator":
            raise ExpressionError(f"不支持的表达式类型: {kind!r}")

        operator = expr.get("op")
        if not isinstance(operator, str) or operator not in _ALLOWED_OPERATORS:
            raise ExpressionError(f"不支持的运算符: {operator!r}")
        args = expr.get("args")
        if not isinstance(args, Sequence) or isinstance(args, (str, bytes)):
            raise ExpressionError("operator.args必须是数组")

        if operator in {"AND", "OR"}:
            if len(args) < 2:
                raise ExpressionError(f"{operator}至少需要两个参数")
            results: list[EvaluationResult] = []
            unknown = False
            for child in args:
                result = self._evaluate(child, context, depth=depth + 1, budget=budget)
                results.append(result)
                if operator == "AND" and result.truth is TruthValue.FALSE:
                    return EvaluationResult(TruthValue.FALSE, reason="AND短路：存在false", children=tuple(results))
                if operator == "OR" and result.truth is TruthValue.TRUE:
                    return EvaluationResult(TruthValue.TRUE, reason="OR短路：存在true", children=tuple(results))
                unknown = unknown or result.truth is TruthValue.UNKNOWN
            truth = TruthValue.UNKNOWN if unknown else (
                TruthValue.TRUE if operator == "AND" else TruthValue.FALSE
            )
            return EvaluationResult(truth, reason=f"{operator}计算完成", children=tuple(results))

        if operator == "NOT":
            _require_arity(operator, args, 1)
            child = self._evaluate(args[0], context, depth=depth + 1, budget=budget)
            truth = {
                TruthValue.TRUE: TruthValue.FALSE,
                TruthValue.FALSE: TruthValue.TRUE,
                TruthValue.UNKNOWN: TruthValue.UNKNOWN,
            }[child.truth]
            return EvaluationResult(truth, reason="NOT计算完成", children=(child,))

        if operator in {"IN", "NOT_IN"}:
            _require_arity(operator, args, 2)
            left = self._evaluate(args[0], context, depth=depth + 1, budget=budget)
            right = self._evaluate(args[1], context, depth=depth + 1, budget=budget)
            if left.truth is TruthValue.UNKNOWN or right.truth is TruthValue.UNKNOWN:
                return EvaluationResult(TruthValue.UNKNOWN, reason="IN输入不可用", children=(left, right))
            if not isinstance(right.value, (list, tuple, set, frozenset)):
                raise ExpressionError("IN右侧必须是数组或集合")
            matched = left.value in right.value
            if operator == "NOT_IN":
                matched = not matched
            return EvaluationResult(TruthValue.TRUE if matched else TruthValue.FALSE, matched, children=(left, right))

        if operator == "BETWEEN":
            _require_arity(operator, args, 3)
            left, lower, upper = (
                self._evaluate(arg, context, depth=depth + 1, budget=budget) for arg in args
            )
            children = (left, lower, upper)
            if any(item.truth is TruthValue.UNKNOWN for item in children):
                return EvaluationResult(TruthValue.UNKNOWN, reason="BETWEEN输入不可用", children=children)
            try:
                matched = lower.value <= left.value <= upper.value
            except TypeError as exc:
                raise ExpressionError("BETWEEN参数类型不兼容") from exc
            return EvaluationResult(TruthValue.TRUE if matched else TruthValue.FALSE, left.value, children=children)

        _require_arity(operator, args, 2)
        left = self._evaluate(args[0], context, depth=depth + 1, budget=budget)
        right = self._evaluate(args[1], context, depth=depth + 1, budget=budget)
        children = (left, right)
        if any(item.truth is TruthValue.UNKNOWN for item in children):
            return EvaluationResult(TruthValue.UNKNOWN, reason=f"{operator}输入不可用", children=children)
        try:
            matched = {
                "EQ": lambda: left.value == right.value,
                "NE": lambda: left.value != right.value,
                "GT": lambda: left.value > right.value,
                "GTE": lambda: left.value >= right.value,
                "LT": lambda: left.value < right.value,
                "LTE": lambda: left.value <= right.value,
            }[operator]()
        except TypeError as exc:
            raise ExpressionError(f"{operator}参数类型不兼容") from exc
        return EvaluationResult(TruthValue.TRUE if matched else TruthValue.FALSE, left.value, children=children)


def _truth(value: Any) -> TruthValue:
    if value is None:
        return TruthValue.UNKNOWN
    if isinstance(value, bool):
        return TruthValue.TRUE if value else TruthValue.FALSE
    return TruthValue.TRUE if bool(value) else TruthValue.FALSE


def _require_arity(operator: str, args: Sequence[Any], expected: int) -> None:
    if len(args) != expected:
        raise ExpressionError(f"{operator}需要{expected}个参数，实际为{len(args)}")
