"""Immutable, hashable contracts for published strategy node versions."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import inspect
import json
import math
import textwrap
from typing import Any, Mapping, Sequence

from backend.strategy_v2.domain.node_registry import NodeDefinition, NodeRegistry
from backend.strategy_v2.indicators.feature_specs import (
    FeatureSpec,
    build_all_feature_specs,
)


CONTRACT_SCHEMA_VERSION = 1


class NodeVersionContractError(ValueError):
    """A stored node reference no longer matches its declared immutable contract."""


def _normalise(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise NodeVersionContractError("node contract contains a non-finite number")
        return round(value, 12)
    if isinstance(value, Mapping):
        return {str(key): _normalise(item) for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))}
    if isinstance(value, (list, tuple)):
        return [_normalise(item) for item in value]
    raise NodeVersionContractError(f"unsupported node contract value: {type(value).__name__}")


def _canonical_hash(value: Any) -> str:
    payload = json.dumps(_normalise(value), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _resolve_feature_key(key: str, specs: Mapping[str, FeatureSpec]) -> tuple[str, int, str | None]:
    offset = 0
    candidate = key
    if candidate.startswith("prev_"):
        candidate = candidate[5:]
        offset = -1
    if candidate in specs:
        return candidate, offset, None
    for prefix in ("stock_", "index_", "sector_"):
        if candidate.startswith(prefix):
            scoped = candidate[len(prefix):]
            if scoped in specs:
                return scoped, offset, prefix[:-1]
    return candidate, offset, None


@dataclass(frozen=True, slots=True)
class NodeFeatureBinding:
    input_key: str
    feature_id: str | None
    asset_scope: str | None
    series_offset: int
    binding_status: str
    semantic_version: str | None
    implementation_version: str | None
    formula_hash: str | None
    unit: str | None
    unit_semantics: str | None
    warmup_bars: int | None
    window_semantics: str | None
    missing_policy: str | None
    formula: str | None
    parameters: tuple[tuple[str, int | float | str], ...] | None
    input_fields: tuple[str, ...]
    input_timeframes: tuple[str, ...]
    supported_assets: tuple[str, ...]
    requires_completed_bar: bool | None
    required_metadata: tuple[str, ...]
    output_type: str | None
    allowed_values: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        payload = {
            "input_key": self.input_key, "feature_id": self.feature_id,
            "asset_scope": self.asset_scope, "series_offset": self.series_offset,
            "binding_status": self.binding_status,
            "semantic_version": self.semantic_version,
            "implementation_version": self.implementation_version,
            "formula_hash": self.formula_hash, "unit": self.unit,
            "unit_semantics": self.unit_semantics, "warmup_bars": self.warmup_bars,
            "window_semantics": self.window_semantics, "missing_policy": self.missing_policy,
            "formula": self.formula, "parameters": self.parameters,
            "input_fields": self.input_fields, "input_timeframes": self.input_timeframes,
            "supported_assets": self.supported_assets,
            "requires_completed_bar": self.requires_completed_bar,
            "required_metadata": self.required_metadata,
            "output_type": self.output_type,
        }
        # Preserve legacy contract hashes for numeric/boolean features.
        if self.allowed_values:
            payload["allowed_values"] = list(self.allowed_values)
        return payload


@dataclass(frozen=True, slots=True)
class NodeVersionContract:
    node_id: str
    node_version: int
    contract_schema_version: int
    contract_status: str
    contract_hash: str
    evaluator_source_status: str
    evaluator_source_hash: str | None
    feature_bindings: tuple[NodeFeatureBinding, ...]
    test_status: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id, "node_version": self.node_version,
            "contract_schema_version": self.contract_schema_version,
            "contract_status": self.contract_status, "contract_hash": self.contract_hash,
            "evaluator_source_status": self.evaluator_source_status,
            "evaluator_source_hash": self.evaluator_source_hash,
            "feature_bindings": [item.as_dict() for item in self.feature_bindings],
            "test_status": self.test_status,
        }


def _build_feature_binding(
    input_key: str,
    specs: Mapping[str, FeatureSpec],
    *,
    expected_unit: str | None = None,
    expected_type: str | None = None,
) -> NodeFeatureBinding:
    feature_id, offset, asset_scope = _resolve_feature_key(input_key, specs)
    spec = specs.get(feature_id)
    if spec is None:
        return NodeFeatureBinding(
            input_key, None, asset_scope, offset, "not_in_feature_spec",
            None, None, None, expected_unit, None, None, None, None,
            None, None, (), (), (), None, (), expected_type, (),
        )
    status = "bound"
    if asset_scope is not None and asset_scope not in spec.asset_scope:
        status = "asset_scope_mismatch"
    if expected_unit and expected_unit != spec.unit:
        status = "unit_mismatch"
    if expected_type and expected_type != spec.output_type:
        status = "type_mismatch"
    return NodeFeatureBinding(
        input_key=input_key, feature_id=feature_id, asset_scope=asset_scope,
        series_offset=offset, binding_status=status,
        semantic_version=spec.semantic_version,
        implementation_version=spec.implementation_version,
        formula_hash=_canonical_hash(spec.formula),
        unit=spec.unit, unit_semantics=spec.unit_semantics,
        warmup_bars=spec.warmup_bars,
        window_semantics=spec.window_semantics,
        missing_policy=spec.missing_policy,
        formula=spec.formula, parameters=spec.parameters,
        input_fields=spec.input_fields, input_timeframes=spec.input_timeframes,
        supported_assets=spec.asset_scope,
        requires_completed_bar=spec.requires_completed_bar,
        required_metadata=spec.required_metadata,
        output_type=spec.output_type,
        allowed_values=spec.allowed_values,
    )


def build_node_version_contract(
    definition: NodeDefinition,
    *,
    feature_specs: Sequence[FeatureSpec] | None = None,
) -> NodeVersionContract:
    specs = {item.feature_id: item for item in (
        feature_specs or build_all_feature_specs()
    )}
    bindings = tuple(
        _build_feature_binding(
            input_key, specs,
            expected_unit=definition.input_units.get(input_key),
            expected_type=definition.feature_input_types.get(input_key),
        )
        for input_key in definition.required_features
    )

    source_hash = None
    source_status = "unavailable"
    try:
        source = textwrap.dedent(inspect.getsource(definition.evaluator))
        source_hash = hashlib.sha256(source.encode("utf-8")).hexdigest()
        source_status = "captured"
    except (OSError, TypeError):
        source = None

    payload = {
        "contract_schema_version": CONTRACT_SCHEMA_VERSION,
        "node_id": definition.node_id,
        "node_version": definition.version,
        "category": definition.category,
        "parameter_schema": definition.parameter_schema,
        "output_type": definition.output_type,
        "required_timeframes": definition.required_timeframes,
        "required_features": definition.required_features,
        "feature_input_types": definition.feature_input_types,
        "warmup_bars": definition.warmup_bars,
        "input_units": definition.input_units,
        "output_unit": definition.output_unit,
        "output_minimum": definition.output_minimum,
        "output_maximum": definition.output_maximum,
        "missing_policy": definition.missing_policy,
        "quality_requirements": definition.quality_requirements,
        "pure": definition.pure,
        "status": definition.status,
        "formula": definition.formula,
        "evaluator_source_hash": source_hash,
        "feature_bindings": [item.as_dict() for item in bindings],
    }
    status = "bound" if source_status == "captured" and all(
        item.binding_status == "bound" for item in bindings
    ) else "partial"
    return NodeVersionContract(
        node_id=definition.node_id, node_version=definition.version,
        contract_schema_version=CONTRACT_SCHEMA_VERSION,
        contract_status=status, contract_hash=_canonical_hash(payload),
        evaluator_source_status=source_status, evaluator_source_hash=source_hash,
        feature_bindings=bindings, test_status=definition.test_status,
    )


def validate_node_version_reference(
    registry: NodeRegistry,
    *,
    node_id: str,
    node_version: int,
    expected_contract_hash: str,
    feature_specs: Sequence[FeatureSpec] | None = None,
) -> NodeVersionContract:
    try:
        definition = registry.get(node_id, node_version)
    except KeyError as exc:
        raise NodeVersionContractError(f"node version is not registered: {node_id}@{node_version}") from exc
    actual = build_node_version_contract(definition, feature_specs=feature_specs)
    if actual.contract_hash != expected_contract_hash:
        raise NodeVersionContractError(
            f"node contract changed without a version bump: {node_id}@{node_version}"
        )
    return actual


def build_node_contract_manifest(
    registry: NodeRegistry,
    dependencies: Sequence[tuple[str, int]],
    *,
    feature_dependencies: Sequence[str] = (),
    feature_specs: Sequence[FeatureSpec] | None = None,
) -> dict[str, Any]:
    specs = {item.feature_id: item for item in (
        feature_specs or build_indicator_feature_specs()
    )}
    feature_contracts = [
        _build_feature_binding(key, specs).as_dict()
        for key in sorted(set(feature_dependencies))
    ]
    contracts = [
        build_node_version_contract(registry.get(node_id, version), feature_specs=feature_specs).as_dict()
        for node_id, version in sorted(set(dependencies))
    ]
    feature_manifest_hash = _canonical_hash(feature_contracts)
    manifest_hash = _canonical_hash({
        "nodes": [
            {"node_id": item["node_id"], "node_version": item["node_version"],
             "contract_hash": item["contract_hash"]}
            for item in contracts
        ],
        "features": feature_contracts,
    })
    return {
        "contract_schema_version": CONTRACT_SCHEMA_VERSION,
        "contracts": contracts,
        "feature_contracts": feature_contracts,
        "feature_manifest_hash": feature_manifest_hash,
        "manifest_hash": manifest_hash,
    }


__all__ = [
    "NodeVersionContractError", "NodeFeatureBinding", "NodeVersionContract",
    "build_node_version_contract", "validate_node_version_reference",
    "build_node_contract_manifest",
]
