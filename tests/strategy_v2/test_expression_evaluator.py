from __future__ import annotations

import pytest

from backend.strategy_v2.domain.expressions import (
    EvaluationContext, ExpressionError, ExpressionEvaluator, TruthValue,
)
from backend.strategy_v2.domain.node_registry import NodeDefinition, NodeRegistry, NodeResult


def op(name: str, *args: dict) -> dict:
    return {"type": "operator", "op": name, "args": list(args)}


def feature(key: str) -> dict:
    return {"type": "feature", "key": key}


def literal(value) -> dict:
    return {"type": "literal", "value": value}


def test_and_or_not_and_in_operators() -> None:
    evaluator = ExpressionEvaluator()
    context = EvaluationContext(features={"macd_red": True, "kdj": 18, "sector": "半导体"})
    expression = op(
        "AND",
        feature("macd_red"),
        op("OR", op("LT", feature("kdj"), literal(20)), op("EQ", feature("kdj"), literal(50))),
        op("IN", feature("sector"), literal(["半导体", "算力"])),
        op("NOT", op("EQ", feature("kdj"), literal(80))),
    )
    assert evaluator.evaluate(expression, context).truth is TruthValue.TRUE


def test_missing_feature_propagates_unknown_and_fails_closed() -> None:
    evaluator = ExpressionEvaluator()
    result = evaluator.evaluate(op("AND", feature("missing"), feature("ready")), EvaluationContext())
    assert result.truth is TruthValue.UNKNOWN
    assert result.matched is None


def test_boolean_short_circuit_preserves_truth_table() -> None:
    evaluator = ExpressionEvaluator()
    context = EvaluationContext(features={"no": False, "unknown": None})
    assert evaluator.evaluate(op("AND", feature("no"), feature("unknown")), context).truth is TruthValue.FALSE
    assert evaluator.evaluate(op("OR", feature("no"), feature("unknown")), context).truth is TruthValue.UNKNOWN


def test_between_and_not_in() -> None:
    evaluator = ExpressionEvaluator()
    context = EvaluationContext(features={"price": 102, "rating": "AA"})
    assert evaluator.evaluate(op("BETWEEN", feature("price"), literal(100), literal(105)), context).matched
    assert evaluator.evaluate(op("NOT_IN", feature("rating"), literal(["A", "BBB"])), context).matched


def test_node_registry_is_versioned_and_duplicate_safe() -> None:
    registry = NodeRegistry()
    node = NodeDefinition(
        node_id="indicator.macd.red",
        version=1,
        title="MACD红柱",
        category="momentum",
        parameter_schema={"type": "object", "properties": {}, "additionalProperties": False},
        output_type="boolean",
        evaluator=lambda features, params: NodeResult(
            value=features.get("macd_hist"), matched=features.get("macd_hist", 0) > 0
        ),
    )
    registry.register(node)
    evaluator = ExpressionEvaluator(registry)
    expression = {"type": "node", "node_id": "indicator.macd.red", "version": 1, "params": {}}
    assert evaluator.evaluate(expression, EvaluationContext(features={"macd_hist": 0.12})).matched
    with pytest.raises(ValueError):
        registry.register(node)
    with pytest.raises(KeyError):
        registry.get("indicator.macd.red", 2)


def test_invalid_arity_and_unsafe_operator_are_rejected() -> None:
    evaluator = ExpressionEvaluator()
    with pytest.raises(ExpressionError):
        evaluator.evaluate(op("AND", feature("x")), EvaluationContext(features={"x": True}))
    with pytest.raises(ExpressionError):
        evaluator.evaluate({"type": "operator", "op": "PYTHON_EVAL", "args": []}, EvaluationContext())


def test_expression_size_is_bounded() -> None:
    evaluator = ExpressionEvaluator(max_nodes=3)
    expression = op("AND", feature("a"), op("OR", feature("b"), feature("c")))
    with pytest.raises(ExpressionError):
        evaluator.evaluate(expression, EvaluationContext(features={"a": True, "b": True, "c": True}))

def test_node_parameter_schema_rejects_unknown_or_wrong_typed_values() -> None:
    registry = NodeRegistry()
    registry.register(NodeDefinition(
        node_id="indicator.threshold", version=1, title="阈值测试", category="test",
        parameter_schema={
            "type": "object",
            "properties": {"threshold": {"type": "number", "minimum": 0, "maximum": 10}},
            "required": ["threshold"],
            "additionalProperties": False,
        },
        output_type="boolean",
        evaluator=lambda features, params: NodeResult(matched=True, value=params["threshold"]),
    ))
    evaluator = ExpressionEvaluator(registry)
    base = {"type": "node", "node_id": "indicator.threshold", "version": 1}
    with pytest.raises(ExpressionError):
        evaluator.evaluate({**base, "params": {"threshold": "3"}}, EvaluationContext())
    with pytest.raises(ExpressionError):
        evaluator.evaluate({**base, "params": {"threshold": 3, "unsafe": True}}, EvaluationContext())
    with pytest.raises(ExpressionError):
        evaluator.evaluate({**base, "params": {"threshold": 30}}, EvaluationContext())

def test_typed_numeric_node_output_can_be_used_in_comparison():
    registry = NodeRegistry()
    registry.register(NodeDefinition(
        node_id="feature.score", version=1, title="分数", category="test",
        parameter_schema={"type":"object","properties":{},"additionalProperties":False},
        output_type="number", required_features=("score",),
        feature_input_types={"score":"number"},
        evaluator=lambda features, params: NodeResult(value=features.get("score"), matched=None),
    ))
    evaluator = ExpressionEvaluator(registry)
    expression = op("GT",
        {"type":"node","node_id":"feature.score","version":1,"params":{}},
        literal(5))
    assert evaluator.evaluate(expression, EvaluationContext(features={"score":8})).matched is True
    assert evaluator.evaluate(expression, EvaluationContext(features={"score":None})).truth is TruthValue.UNKNOWN


def test_typed_node_output_mismatch_fails_closed():
    registry = NodeRegistry()
    registry.register(NodeDefinition(
        node_id="feature.numeric", version=1, title="数值", category="test",
        parameter_schema={"type":"object","properties":{},"additionalProperties":False},
        output_type="number",
        evaluator=lambda features, params: NodeResult(value="not-a-number", matched=None),
    ))
    result = ExpressionEvaluator(registry).evaluate(
        {"type":"node","node_id":"feature.numeric","version":1,"params":{}},
        EvaluationContext(),
    )
    assert result.truth is TruthValue.UNKNOWN
