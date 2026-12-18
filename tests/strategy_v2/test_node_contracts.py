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
        value=0.5, matched="yes", data_quality="valid"))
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


def test_builtin_node_requires_closed_fresh_and_unit_checked_feature() -> None:
    node = build_builtin_registry().get("indicator.macd_hist.gt", 1)
    features = {"macd_hist": 0.2, "__meta__": {
        "closed_bar": True, "fresh": False, "warmup_complete": True,
        "feature_units": {"macd_hist": "price"},
        "feature_validity": {"macd_hist": True},
    }}
    assert "新鲜度" in node.validate_inputs(features)
    features["__meta__"]["fresh"] = True
    features["__meta__"]["feature_units"]["macd_hist"] = "percent"
    assert "单位不匹配" in node.validate_inputs(features)



def test_node_version_contract_binds_feature_formula_unit_warmup_and_evaluator():
    from backend.strategy_v2.domain.node_version_contracts import (
        build_node_version_contract, validate_node_version_reference,
    )

    registry = build_builtin_registry()
    node = registry.get("indicator.macd_hist.gt", 1)
    contract = build_node_version_contract(node)
    assert contract.contract_status == "bound"
    assert contract.evaluator_source_status == "captured"
    assert contract.feature_bindings[0].feature_id == "macd_hist"
    assert contract.feature_bindings[0].semantic_version == "1.0.0"
    assert contract.feature_bindings[0].unit == "price"
    assert contract.feature_bindings[0].warmup_bars == 35
    assert validate_node_version_reference(
        registry, node_id=node.node_id, node_version=node.version,
        expected_contract_hash=contract.contract_hash,
    ).contract_hash == contract.contract_hash
    with pytest.raises(ValueError, match="contract changed without a version bump"):
        validate_node_version_reference(
            registry, node_id=node.node_id, node_version=node.version,
            expected_contract_hash="0" * 64,
        )


def test_node_contract_hash_changes_when_feature_semantics_change():
    from dataclasses import replace
    from backend.strategy_v2.domain.node_version_contracts import build_node_version_contract
    from backend.strategy_v2.indicators.service import IndicatorService

    node = build_builtin_registry().get("indicator.macd_hist.gt", 1)
    specs = list(IndicatorService().feature_specs)
    index = next(i for i, spec in enumerate(specs) if spec.feature_id == "macd_hist")
    specs[index] = replace(specs[index], semantic_version="2.0.0")
    before = build_node_version_contract(node)
    after = build_node_version_contract(node, feature_specs=tuple(specs))
    assert before.contract_hash != after.contract_hash


def test_non_indicator_node_inputs_are_explicitly_partial_not_silently_bound():
    from backend.strategy_v2.domain.node_version_contracts import build_node_version_contract

    node = build_builtin_registry().get("indicator.bond_price.gt", 1)
    contract = build_node_version_contract(node)
    assert contract.contract_status == "partial"
    assert all(binding.binding_status == "not_in_feature_spec"
               for binding in contract.feature_bindings)



def test_node_contract_marks_unit_mismatch_as_partial():
    from dataclasses import replace
    from backend.strategy_v2.domain.node_version_contracts import build_node_version_contract

    node = build_builtin_registry().get("indicator.macd_hist.gt", 1)
    bad = replace(node, input_units={"macd_hist": "ratio"})
    contract = build_node_version_contract(bad)
    assert contract.contract_status == "partial"
    assert contract.feature_bindings[0].binding_status == "unit_mismatch"
