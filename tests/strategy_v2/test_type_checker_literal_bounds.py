from __future__ import annotations

from backend.strategy_v2.domain.builtin_nodes import BUILTIN_NODE_REGISTRY
from backend.strategy_v2.domain.type_checker import ExpressionTypeChecker


def feature(key: str) -> dict:
    return {"type": "feature", "key": key}


def literal(value) -> dict:
    return {"type": "literal", "value": value}


def op(name: str, *args: dict) -> dict:
    return {"type": "operator", "op": name, "args": list(args)}


def test_non_finite_numeric_literals_are_rejected() -> None:
    checker = ExpressionTypeChecker(BUILTIN_NODE_REGISTRY)
    for value in (float("nan"), float("inf"), float("-inf")):
        report = checker.validate(op("GT", feature("bond_price"), literal(value)))
        assert not report.valid
        assert any(issue.code == "NON_FINITE_LITERAL" for issue in report.issues)


def test_oversized_array_literal_is_rejected() -> None:
    checker = ExpressionTypeChecker(BUILTIN_NODE_REGISTRY, max_collection_items=2)
    report = checker.validate(op("IN", feature("bond_rating"), literal(["AA", "AAA", "A"])))
    assert not report.valid
    assert any(issue.code == "COLLECTION_TOO_LARGE" for issue in report.issues)


def test_oversized_nested_string_literal_is_rejected() -> None:
    checker = ExpressionTypeChecker(BUILTIN_NODE_REGISTRY, max_string_length=4)
    report = checker.validate(op("EQ", literal({"name": "too-long"}), literal({"name": "okay"})))
    assert not report.valid
    assert any(issue.code == "STRING_LITERAL_TOO_LONG" for issue in report.issues)


def test_nested_non_finite_literal_is_rejected() -> None:
    checker = ExpressionTypeChecker(BUILTIN_NODE_REGISTRY)
    report = checker.validate(op("EQ", literal({"nested": [float("nan")]}), literal({})))
    assert not report.valid
    assert any(issue.code == "NON_FINITE_LITERAL" for issue in report.issues)


def test_nested_literal_depth_is_bounded() -> None:
    checker = ExpressionTypeChecker(BUILTIN_NODE_REGISTRY, max_depth=2)
    nested = literal([[[1]]])
    report = checker.validate(op("EQ", nested, literal([1])))
    assert not report.valid
    assert any(issue.code == "LITERAL_TOO_DEEP" for issue in report.issues)


def test_node_parameters_use_same_literal_safety_bounds() -> None:
    checker = ExpressionTypeChecker(BUILTIN_NODE_REGISTRY, max_string_length=4)
    expression = {
        "type": "node", "node_id": "indicator.macd_hist.gt", "version": 1,
        "params": {"threshold": 0, "unsafe": {"deep": "longer"}},
    }
    report = checker.validate(expression)
    assert not report.valid
    assert any(issue.code in {"STRING_LITERAL_TOO_LONG", "INVALID_NODE_PARAMS"}
               for issue in report.issues)
