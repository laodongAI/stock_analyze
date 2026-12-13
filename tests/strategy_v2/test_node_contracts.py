from __future__ import annotations

from dataclasses import replace

import pytest

from backend.strategy_v2.domain.builtin_nodes import build_builtin_registry
from backend.strategy_v2.domain.expressions import EvaluationContext, ExpressionEvaluator, TruthValue
from backend.strategy_v2.domain.node_registry import NodeResult


def test_builtin_node_contract_declares_units_quality_and_purity() -> None:
    node = build_builtin_registry().get("indicator.volume_ratio.gt", 1)
    assert node.input_units == {"volume_ratio": "ratio"}
    assert node.output_unit == "boolean"
    assert node.missing_policy == "unknown"
    assert "completed_bar" in node.quality_requirements
    assert node.pure is True


def test_runtime_rejects_wrong_typed_node_result_as_unknown() -> None:
    original = build_builtin_registry().get("indicator.macd_hist.gt", 1)
    bad = replace(original, evaluator=lambda features, params: NodeResult(
        value="yes", matched=True, data_quality="valid"))
    # Use an isolated registry so the immutable built-in registry is untouched.
    from backend.strategy_v2.domain.node_registry import NodeRegistry
    custom = NodeRegistry()
    custom.register(bad)
    result = ExpressionEvaluator(custom).evaluate({
        "type": "node", "node_id": bad.node_id, "version": 1, "params": {"threshold": 0},
    }, EvaluationContext(features={"macd_hist": 0.5, "__meta__": {
        "closed_bar": True, "fresh": True, "warmup_complete": True,
        "feature_units": {"macd_hist": "price"},
        "feature_validity": {"macd_hist": True},
    }}))
    assert result.truth is TruthValue.UNKNOWN
    assert "契约失败" in result.reason


def test_unknown_result_must_carry_non_valid_quality() -> None:
    node = build_builtin_registry().get("indicator.macd_hist.gt", 1)
    with pytest.raises(ValueError, match="UNKNOWN"):
        node.validate_result(NodeResult(value=None, matched=None, data_quality="valid"))
