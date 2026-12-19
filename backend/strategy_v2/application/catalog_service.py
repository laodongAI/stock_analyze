"""Application use cases for the Strategy V2 asset catalog."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from backend.strategy_v2.domain.strategy_contracts import validate_native_contract


class StrategyExpressionValidationError(ValueError):
    def __init__(self, validation: dict[str, Any]) -> None:
        super().__init__("策略表达式校验失败")
        self.validation = validation


class StrategyCatalogService:
    def __init__(self, repository: Any, node_registry: Any, feature_types: Mapping[str, Any]) -> None:
        self._repository = repository
        self._node_registry = node_registry
        self._feature_types = feature_types

    def list_nodes(
        self, *, category: str | None = None, q: str | None = None,
        timeframe: str | None = None, output_type: str | None = None,
        status: str | None = "published",
    ) -> dict[str, Any]:
        if output_type is not None and output_type not in {
            "boolean", "number", "integer", "string", "array", "object",
        }:
            raise ValueError("output_type 无效")
        if status is not None and status not in {"draft", "published", "deprecated"}:
            raise ValueError("status 无效")
        nodes = self._node_registry.list_definitions(category)
        lifecycle = self._repository.list_node_lifecycle() if self._repository is not None else {}
        if q:
            needle = q.casefold()
            nodes = tuple(
                node for node in nodes
                if needle in node.node_id.casefold()
                or needle in node.title.casefold()
                or needle in node.description.casefold()
                or any(needle in tag.casefold() for tag in node.tags)
            )
        if timeframe:
            nodes = tuple(node for node in nodes if timeframe in node.required_timeframes)
        if output_type:
            nodes = tuple(node for node in nodes if node.output_type == output_type)
        if status:
            nodes = tuple(node for node in nodes if lifecycle.get((node.node_id, node.version), node.status) == status)
        return {"ok": True, "nodes": [
            {
                "node_id": node.node_id, "version": node.version, "title": node.title,
                "category": node.category, "description": node.description,
                "formula": node.formula, "tags": list(node.tags),
                "examples": list(node.examples), "status": lifecycle.get((node.node_id, node.version), node.status),
                "test_status": node.test_status, "parameter_schema": node.parameter_schema,
                "output_type": node.output_type,
                "required_timeframes": list(node.required_timeframes),
                "required_features": list(node.required_features),
                "feature_input_types": dict(node.feature_input_types),
                "input_units": dict(node.input_units), "output_unit": node.output_unit,
                "output_minimum": node.output_minimum, "output_maximum": node.output_maximum,
                "missing_policy": node.missing_policy,
                "quality_requirements": list(node.quality_requirements),
                "pure": node.pure, "warmup_bars": node.warmup_bars,
            }
            for node in nodes
        ]}

    def set_node_status(self, node_id: str, version: int, payload: Mapping[str, Any]) -> dict[str, Any]:
        status = payload.get("status")
        reason = payload.get("reason", "")
        known = {(node.node_id, node.version) for node in self._node_registry.list_definitions()}
        if (node_id, version) not in known:
            raise ValueError(f"节点版本不存在: {node_id}@v{version}")
        if status not in {"published", "deprecated"}:
            raise ValueError("节点状态必须是 published/deprecated")
        if not isinstance(reason, str) or len(reason) > 240:
            raise ValueError("reason 必须是240字符以内的说明")
        return {"ok": True, "node": self._repository.set_node_status(node_id, version, status, reason)}

    def list_features(self) -> dict[str, Any]:
        return {"ok": True, "features": [
            {"key": key, "value_type": value.kind}
            for key, value in sorted(self._feature_types.items())
        ]}

    def validate_expression(self, expression: Mapping[str, Any]) -> dict[str, Any]:
        from backend.strategy_v2.domain.type_checker import ExpressionTypeChecker

        if not isinstance(expression, Mapping):
            raise ValueError("expression 必须是对象")
        # The public validation endpoint must use the same immutable element
        # expansion path as asset creation; otherwise the UI rejects valid
        # composite-element references before the save request can reach it.
        if self._repository is not None:
            expression, _ = self._expand_elements(expression)
        validation = ExpressionTypeChecker(self._node_registry).validate(expression).as_dict()
        if validation.get("valid") and self._repository is not None:
            lifecycle = self._repository.list_node_lifecycle()
            deprecated = [
                dependency for dependency in validation.get("node_dependencies", [])
                if isinstance(dependency, Mapping)
                and lifecycle.get((str(dependency.get("node_id", "")), int(dependency.get("version", 0)))) == "deprecated"
            ]
            if deprecated:
                validation["valid"] = False
                validation.setdefault("issues", []).extend({
                    "code": "NODE_DEPRECATED",
                    "message": f"节点 {item.get('node_id')}@v{item.get('version')} 已废弃，不能用于新策略版本",
                    "path": "$",
                } for item in deprecated)
        return validation

    def _expand_elements(self, expression: Mapping[str, Any], seen: tuple[str, ...] = ()) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        if expression.get("type") == "element":
            element_id, version = str(expression.get("element_id") or ""), expression.get("version")
            if not element_id or not isinstance(version, int) or isinstance(version, bool) or version < 1: raise ValueError("element 引用必须包含 element_id 和正整数 version")
            identity = f"{element_id}@v{version}"
            if identity in seen or len(seen) >= 16: raise ValueError("基础元素存在循环引用或嵌套超过16层")
            element = self._repository.get_element(element_id)
            if element["status"] != "active": raise ValueError(f"基础元素 {identity} 已停用/废弃，不能用于新版本")
            record = self._repository.get_element_version(element_id, version)
            expanded, nested = self._expand_elements(record["expression"], (*seen, identity))
            refs = [{"element_id": element_id, "version": version, "content_hash": record["content_hash"]}, *nested]
            unique = {(item["element_id"], item["version"]): item for item in refs}
            return expanded, [unique[key] for key in sorted(unique)]
        result: dict[str, Any] = {}; refs: list[dict[str, Any]] = []
        for key, value in expression.items():
            if isinstance(value, Mapping):
                child, child_refs = self._expand_elements(value, seen); result[str(key)] = child; refs.extend(child_refs)
            elif isinstance(value, list):
                items = []
                for item in value:
                    if isinstance(item, Mapping):
                        child, child_refs = self._expand_elements(item, seen); items.append(child); refs.extend(child_refs)
                    else: items.append(item)
                result[str(key)] = items
            else: result[str(key)] = value
        unique = {(item["element_id"], item["version"]): item for item in refs}
        return result, [unique[key] for key in sorted(unique)]

    def create_element(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        expression = payload.get("expression")
        if not isinstance(expression, Mapping): raise ValueError("expression 必须是对象")
        expanded, refs = self._expand_elements(expression); validation = self.validate_expression(expanded)
        if not validation["valid"]: raise StrategyExpressionValidationError(validation)
        metadata = payload.get("metadata") or {}
        if not isinstance(metadata, Mapping): raise ValueError("metadata 必须是对象")
        meta = {**dict(metadata), "source_expression": dict(expression), "element_dependencies": refs}
        version = self._repository.create_element(name=str(payload.get("name") or ""), description=str(payload.get("description") or ""), expression=expanded, validation=validation, metadata=meta)
        return {"ok": True, "element": self._repository.get_element(version["element_id"]), "version": version}

    def create_element_version(self, element_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        expression = payload.get("expression")
        if not isinstance(expression, Mapping): raise ValueError("expression 必须是对象")
        expanded, refs = self._expand_elements(expression); validation = self.validate_expression(expanded)
        if not validation["valid"]: raise StrategyExpressionValidationError(validation)
        metadata = payload.get("metadata") or {}
        if not isinstance(metadata, Mapping): raise ValueError("metadata 必须是对象")
        meta = {**dict(metadata), "source_expression": dict(expression), "element_dependencies": refs}
        return {"ok": True, "version": self._repository.create_element_version(element_id, expression=expanded, validation=validation, metadata=meta)}

    def list_elements(self, *, status: str | None, q: str | None) -> dict[str, Any]:
        if status is not None and status not in {"active", "deprecated", "archived"}: raise ValueError("基础元素状态无效")
        if self._repository is None:
            return {"ok": True, "elements": []}
        return {"ok": True, "elements": self._repository.list_elements(status=status, q=q)}

    def get_element(self, element_id: str) -> dict[str, Any]:
        if self._repository is None:
            raise ValueError("基础元素不存在")
        return {"ok": True, "element": self._repository.get_element(element_id)}
    def list_element_versions(self, element_id: str) -> dict[str, Any]:
        if self._repository is None:
            raise ValueError("基础元素不存在")
        return {"ok": True, "versions": self._repository.list_element_versions(element_id)}

    def set_element_status(self, element_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        status, reason = payload.get("status"), payload.get("reason", "")
        if status not in {"active", "deprecated", "archived"}: raise ValueError("status 必须是 active/deprecated/archived")
        if not isinstance(reason, str) or len(reason) > 240: raise ValueError("reason 必须是240字符以内的说明")
        return {"ok": True, "element": self._repository.set_element_status(element_id, status, reason)}

    @staticmethod
    def _validate_native_contract(strategy_type: str, metadata: Mapping[str, Any], expected_version: int) -> None:
        contract = metadata.get("native_contract")
        if contract is None:
            return
        if not isinstance(contract, Mapping):
            raise ValueError("metadata.native_contract 必须是对象")
        source = contract.get("source")
        if not isinstance(source, Mapping) or source.get("version") != expected_version:
            raise ValueError(f"native_contract.source.version 必须等于即将发布的版本 v{expected_version}")
        validate_native_contract(strategy_type, contract)

    def create_asset(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        expression = payload.get("expression")
        if not isinstance(expression, Mapping):
            raise ValueError("expression 必须是对象")
        expanded, element_refs = self._expand_elements(expression)
        validation = self.validate_expression(expanded)
        if not validation["valid"]: raise StrategyExpressionValidationError(validation)
        metadata = payload.get("metadata") or {}
        if not isinstance(metadata, Mapping): raise ValueError("metadata 必须是对象")
        if not isinstance(payload.get("name"), str) or not isinstance(payload.get("strategy_type"), str): raise ValueError("name 和 strategy_type 必须是字符串")
        meta = {**dict(metadata), "source_expression": dict(expression), "element_dependencies": element_refs}
        self._validate_native_contract(payload["strategy_type"], meta, 1)
        meta["validation"] = validation
        version = self._repository.create_asset(name=payload["name"], strategy_type=payload["strategy_type"], description=str(payload.get("description", "")), expression=expanded, validation=validation, metadata=meta)
        return {"ok": True, "asset": self._repository.get_asset(version["asset_id"]), "version": version}

    def create_version(self, asset_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        expression = payload.get("expression")
        if not isinstance(expression, Mapping):
            raise ValueError("expression 必须是对象")
        expanded, element_refs = self._expand_elements(expression)
        validation = self.validate_expression(expanded)
        if not validation["valid"]: raise StrategyExpressionValidationError(validation)
        metadata = payload.get("metadata") or {}
        if not isinstance(metadata, Mapping): raise ValueError("metadata 必须是对象")
        meta = {**dict(metadata), "source_expression": dict(expression), "element_dependencies": element_refs}
        asset = self._repository.get_asset(asset_id)
        next_version = int(asset.get("latest_version") or 0) + 1
        self._validate_native_contract(str(asset["strategy_type"]), meta, next_version)
        meta["validation"] = validation
        return {"ok": True, "version": self._repository.create_version(asset_id, expression=expanded, validation=validation, metadata=meta)}

    def list_assets(self, *, strategy_type: str | None, limit: int, offset: int) -> dict[str, Any]:
        if strategy_type is not None and strategy_type not in {"selection", "buy", "sell", "risk"}:
            raise ValueError("strategy_type 必须是 selection/buy/sell/risk")
        return {"ok": True, "assets": self._repository.list_assets(
            strategy_type=strategy_type, limit=limit, offset=offset,
        )}

    def get_asset(self, asset_id: str) -> dict[str, Any]:
        return {"ok": True, "asset": self._repository.get_asset(asset_id)}

    def set_asset_status(self, asset_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        status = payload.get("status")
        reason = payload.get("reason", "")
        if status not in {"active", "deprecated", "archived"}:
            raise ValueError("status 必须是 active/deprecated/archived")
        if not isinstance(reason, str) or len(reason) > 240:
            raise ValueError("reason 必须是240字符以内的说明")
        return {"ok": True, "asset": self._repository.set_asset_status(asset_id, status, reason)}

    def list_versions(self, asset_id: str) -> dict[str, Any]:
        return {"ok": True, "versions": self._repository.list_versions(asset_id)}


__all__ = ["StrategyCatalogService"]
