"""Static type checker for the strategy expression AST.

The checker is deliberately independent from runtime market data. It validates
shape, operator arity, type compatibility, registered node versions and the
feature contract before an expression can be persisted or executed.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Mapping, Sequence

from backend.strategy_v2.indicators.feature_specs import build_all_feature_specs

from .node_registry import NodeRegistry
from .node_version_contracts import build_node_contract_manifest


@dataclass(frozen=True, slots=True)
class TypeIssue:
    code: str
    message: str
    path: str


@dataclass(frozen=True, slots=True)
class StaticType:
    kind: str
    item_type: "StaticType | None" = None

    def accepts(self, other: "StaticType") -> bool:
        if self.kind == "any" or other.kind == "any":
            return True
        if self.kind == other.kind:
            return self.kind != "array" or self.item_type is None or other.item_type is None or self.item_type.accepts(other.item_type)
        return {self.kind, other.kind} <= {"integer", "number"}


BOOL = StaticType("boolean")
NUMBER = StaticType("number")
STRING = StaticType("string")
ANY = StaticType("any")
NULL = StaticType("null")

DEFAULT_FEATURE_TYPES: dict[str, StaticType] = {
    # Reserved sentinel: imported legacy contracts stay UNKNOWN until a native evaluator exists.
    "__v1_migration_contract_not_executable__": BOOL,
    # V2 indicator snapshot (calculated from the selected bond and timeframe).
    "macd_dif": NUMBER, "macd_dea": NUMBER, "macd_hist": NUMBER,
    "kdj_k": NUMBER, "kdj_d": NUMBER, "kdj_j": NUMBER, "rsi": NUMBER,
    "atr": NUMBER, "volume_sma": NUMBER, "volume_ratio": NUMBER,
    "change_pct": NUMBER, "ma5": NUMBER, "ma10": NUMBER, "ma20": NUMBER,
    "ema12": NUMBER, "ema26": NUMBER,
    # V1 point-in-time bond profile / market tick adapter.
    "stock_bond_relative_strength": NUMBER, "bar_timestamp": STRING,
    "timeframe": STRING, "bond_price": NUMBER, "bond_amount": NUMBER,
    "premium_rate": NUMBER, "stock_code": STRING, "stock_price": NUMBER,
    "stock_chg": NUMBER, "stock_change_pct": NUMBER, "bond_change_pct": NUMBER,
    "market_regime": STRING, "bond_rating": STRING, "remaining_years": NUMBER,
    "is_suspended": BOOL, "is_redeem_risk": BOOL,
    # Point-in-time bond FeatureSpecs remain unavailable to strategy expressions
    # until source coverage, Golden Vectors and replay parity are verified.
}

# Explicit timeframe-qualified indicator keys are separate feature inputs.
# Their source timeframe is also recorded in ValidationReport.required_timeframes.
_MTF_INDICATOR_KEYS = (
    "macd_dif", "macd_dea", "macd_hist", "kdj_k", "kdj_d", "kdj_j",
    "rsi", "atr", "volume_sma", "volume_ratio", "change_pct",
    "ma5", "ma10", "ma20", "ema12", "ema26",
)
_MTF_DERIVED_FEATURE_KEYS = (
    "volume_ratio_same_slot", "support_price", "resistance_price",
    "support_distance_pct", "resistance_distance_pct",
    "support_touch_count", "resistance_touch_count", "risk_reward_to_resistance",
    "volume_profile_poc", "volume_area_high", "volume_area_low",
    "volume_node_above", "volume_node_below", "volume_profile_support",
    "volume_profile_resistance", "volume_profile_support_distance_pct",
    "volume_profile_resistance_distance_pct", "volume_profile_coverage",
)
_MTF_FEATURE_TIMEFRAMES: dict[str, str] = {}
for _timeframe in ("5m", "15m", "30m", "60m"):
    for _bar_key in ("open", "high", "low", "close", "volume"):
        _feature_key = f"{_bar_key}_{_timeframe}"
        DEFAULT_FEATURE_TYPES[_feature_key] = NUMBER
        _MTF_FEATURE_TIMEFRAMES[_feature_key] = _timeframe
for _timeframe in ("5m", "15m", "30m", "60m"):
    for _key in _MTF_INDICATOR_KEYS:
        for _feature_key in (f"{_key}_{_timeframe}", f"prev_{_key}_{_timeframe}"):
            DEFAULT_FEATURE_TYPES[_feature_key] = NUMBER
            _MTF_FEATURE_TIMEFRAMES[_feature_key] = _timeframe
    for _key in _MTF_DERIVED_FEATURE_KEYS:
        _feature_key = f"{_key}_{_timeframe}"
        DEFAULT_FEATURE_TYPES[_feature_key] = NUMBER
        _MTF_FEATURE_TIMEFRAMES[_feature_key] = _timeframe

# Prior-bar values are explicit features for causal crossover/slope nodes.
_BASE_INDICATOR_KEYS = (
    "macd_dif", "macd_dea", "macd_hist", "kdj_k", "kdj_d", "kdj_j",
    "rsi", "atr", "volume_ratio", "change_pct", "ma5", "ma10",
    "ma20", "ema12", "ema26",
)
for _indicator_key in _BASE_INDICATOR_KEYS:
    DEFAULT_FEATURE_TYPES[f"prev_{_indicator_key}"] = NUMBER

# Namespaced indicator features are populated only when the corresponding
# stock/index/sector series has been loaded and passed its own quality gates.
for _asset_prefix in ("stock", "index", "sector"):
    for _indicator_key in _BASE_INDICATOR_KEYS:
        DEFAULT_FEATURE_TYPES[f"{_asset_prefix}_{_indicator_key}"] = NUMBER
        DEFAULT_FEATURE_TYPES[f"prev_{_asset_prefix}_{_indicator_key}"] = NUMBER


@dataclass(frozen=True, slots=True)
class ValidationReport:
    valid: bool
    output_type: str | None
    issues: tuple[TypeIssue, ...] = ()
    node_dependencies: tuple[tuple[str, int], ...] = ()
    feature_dependencies: tuple[str, ...] = ()
    required_timeframes: tuple[str, ...] = ()
    warmup_bars: int = 0
    node_contracts: tuple[Mapping[str, Any], ...] = ()
    feature_contracts: tuple[Mapping[str, Any], ...] = ()
    feature_contract_manifest_hash: str | None = None
    node_contract_manifest_hash: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid, "output_type": self.output_type,
            "issues": [{"code": i.code, "message": i.message, "path": i.path} for i in self.issues],
            "node_dependencies": [{"node_id": n, "version": v} for n, v in self.node_dependencies],
            "feature_dependencies": list(self.feature_dependencies),
            "required_timeframes": list(self.required_timeframes),
            "warmup_bars": self.warmup_bars,
            "node_contracts": [dict(item) for item in self.node_contracts],
            "feature_contracts": [dict(item) for item in self.feature_contracts],
            "feature_contract_manifest_hash": self.feature_contract_manifest_hash,
            "node_contract_manifest_hash": self.node_contract_manifest_hash,
        }


class ExpressionTypeChecker:
    """Validate an AST against a versioned registry and a closed feature catalog."""

    def __init__(self, registry: NodeRegistry, feature_types: Mapping[str, StaticType] | None = None,
                 *, max_depth: int = 16, max_nodes: int = 128,
                 max_collection_items: int = 256, max_string_length: int = 4096) -> None:
        self.registry = registry
        self.feature_types = dict(feature_types or DEFAULT_FEATURE_TYPES)
        self.max_depth, self.max_nodes = max_depth, max_nodes
        self.max_collection_items = max_collection_items
        self.max_string_length = max_string_length

    def validate(self, expression: Mapping[str, Any]) -> ValidationReport:
        self._issues: list[TypeIssue] = []
        self._nodes: set[tuple[str, int]] = set()
        self._features: set[str] = set()
        self._timeframes: set[str] = set()
        self._warmup = 0
        self._count = 0
        self._literal_count = 0
        result = self._infer(expression, "$", 0)
        if result is not None and result.kind != "boolean":
            self._issue("ROOT_NOT_BOOLEAN", f"策略根表达式必须返回 boolean，当前为 {result.kind}", "$")
        node_manifest = build_node_contract_manifest(
            self.registry, tuple(sorted(self._nodes)),
            feature_dependencies=tuple(sorted(self._features)),
            feature_specs=build_all_feature_specs(),
        )
        return ValidationReport(
            valid=not self._issues and result is not None,
            output_type=result.kind if result else None,
            issues=tuple(self._issues),
            node_dependencies=tuple(sorted(self._nodes)),
            feature_dependencies=tuple(sorted(self._features)),
            required_timeframes=tuple(sorted(self._timeframes)),
            warmup_bars=self._warmup,
            node_contracts=tuple(node_manifest["contracts"]),
            feature_contracts=tuple(node_manifest["feature_contracts"]),
            feature_contract_manifest_hash=node_manifest["feature_manifest_hash"],
            node_contract_manifest_hash=node_manifest["manifest_hash"],
        )

    def _issue(self, code: str, message: str, path: str) -> None:
        self._issues.append(TypeIssue(code, message, path))

    def _infer(self, expr: Any, path: str, depth: int) -> StaticType | None:
        self._count += 1
        if self._count > self.max_nodes:
            self._issue("EXPRESSION_TOO_LARGE", f"表达式节点数超过 {self.max_nodes}", path)
            return None
        if depth > self.max_depth:
            self._issue("EXPRESSION_TOO_DEEP", f"表达式深度超过 {self.max_depth}", path)
            return None
        if not isinstance(expr, Mapping):
            self._issue("INVALID_NODE", "表达式节点必须是对象", path)
            return None
        kind = expr.get("type")
        if not isinstance(kind, str):
            self._issue("UNKNOWN_EXPRESSION_KIND", "表达式 type 必须是字符串", path)
            return None
        allowed_fields = {
            "literal": {"type", "value"},
            "feature": {"type", "key"},
            "node": {"type", "node_id", "version", "params"},
            "operator": {"type", "op", "args"},
        }.get(kind)
        if allowed_fields is not None:
            unknown = sorted(set(expr) - allowed_fields)
            if unknown:
                self._issue("UNKNOWN_FIELDS", f"表达式包含未定义字段: {', '.join(unknown)}", path)
                return None
        if kind == "literal":
            if "value" not in expr:
                self._issue("MISSING_LITERAL_VALUE", "literal 必须提供 value 字段", path)
                return None
            value = expr.get("value")
            if not self._validate_literal_bounds(value, path, 0):
                return None
            return self._literal_type(value)
        if kind == "feature":
            key = expr.get("key")
            if not isinstance(key, str) or not key:
                self._issue("INVALID_FEATURE", "feature.key 必须是非空字符串", path)
                return None
            feature_type = self.feature_types.get(key)
            if feature_type is None:
                self._issue("UNKNOWN_FEATURE", f"未注册特征: {key}", path)
                return None
            self._features.add(key)
            timeframe = _MTF_FEATURE_TIMEFRAMES.get(key)
            if timeframe:
                self._timeframes.add(timeframe)
            return feature_type
        if kind == "node":
            node_id, version = expr.get("node_id"), expr.get("version")
            if not isinstance(node_id, str) or not node_id or not isinstance(version, int) or isinstance(version, bool) or version < 1:
                self._issue("INVALID_NODE_REFERENCE", "节点引用必须指定 node_id 和正整数 version", path)
                return None
            try:
                definition = self.registry.get(node_id, version)
            except KeyError:
                self._issue("UNKNOWN_NODE_VERSION", f"节点版本不存在: {node_id}@{version}", path)
                return None
            if definition.status != "published":
                self._issue("NODE_NOT_EXECUTABLE", f"节点状态 {definition.status} 不允许策略引用", path)
                return None
            params = expr.get("params", {})
            if not isinstance(params, Mapping):
                self._issue("INVALID_NODE_PARAMS", "节点参数必须是对象", path)
                return None
            if not self._validate_literal_bounds(params, f"{path}.params", 0):
                return None
            try:
                definition.validate_params(params)
            except (TypeError, ValueError) as exc:
                self._issue("INVALID_NODE_PARAMS", str(exc), path)
                return None
            self._nodes.add((node_id, version))
            self._timeframes.update(definition.required_timeframes)
            for feature_key in definition.required_features:
                if feature_key not in self.feature_types:
                    self._issue("UNKNOWN_NODE_FEATURE", f"节点依赖未注册特征: {feature_key}", path)
                self._features.add(feature_key)
            expected_inputs = {"boolean": BOOL, "number": NUMBER, "integer": StaticType("integer"),
                               "string": STRING, "array": StaticType("array", ANY), "object": StaticType("object")}
            for feature_key, expected_name in definition.feature_input_types.items():
                actual_type = self.feature_types.get(feature_key)
                expected_type = expected_inputs.get(expected_name)
                if expected_type is None:
                    self._issue("INVALID_NODE_INPUT_CONTRACT", f"节点输入类型声明无效: {feature_key} -> {expected_name}", path)
                elif actual_type is None:
                    self._issue("UNKNOWN_NODE_FEATURE", f"节点依赖未注册特征: {feature_key}", path)
                    self._features.add(feature_key)
                elif not expected_type.accepts(actual_type):
                    self._issue("NODE_INPUT_TYPE_MISMATCH",
                                f"节点 {node_id} 需要 {feature_key}:{expected_name}，特征目录声明为 {actual_type.kind}", path)
                self._features.add(feature_key)
            self._warmup = max(self._warmup, definition.warmup_bars)
            kind_map = {"boolean": BOOL, "number": NUMBER, "integer": StaticType("integer"),
                        "string": STRING, "array": StaticType("array", ANY), "object": StaticType("object")}
            output = kind_map.get(definition.output_type)
            if output is None:
                self._issue("UNSUPPORTED_NODE_OUTPUT", f"不支持的节点输出类型: {definition.output_type}", path)
            return output
        if kind != "operator":
            self._issue("UNKNOWN_EXPRESSION_KIND", f"不支持的表达式类型: {kind!r}", path)
            return None
        op = expr.get("op")
        if not isinstance(op, str):
            self._issue("UNKNOWN_OPERATOR", "operator.op 必须是字符串", path)
            return None
        args = expr.get("args")
        if not isinstance(args, Sequence) or isinstance(args, (str, bytes)):
            self._issue("INVALID_ARGUMENTS", "operator.args 必须是数组", path)
            return None
        arities = {"AND": (2, 16), "OR": (2, 16), "NOT": (1, 1), "IN": (2, 2),
                   "NOT_IN": (2, 2), "EQ": (2, 2), "NE": (2, 2), "GT": (2, 2),
                   "GTE": (2, 2), "LT": (2, 2), "LTE": (2, 2), "BETWEEN": (3, 3)}
        if op not in arities:
            self._issue("UNKNOWN_OPERATOR", f"不支持的运算符: {op!r}", path)
            return None
        low, high = arities[op]
        if not low <= len(args) <= high:
            self._issue("INVALID_ARITY", f"{op} 参数数量应为 {low}..{high}", path)
            return None
        types = [self._infer(arg, f"{path}.args[{i}]", depth + 1) for i, arg in enumerate(args)]
        if any(t is None for t in types):
            return BOOL
        concrete = [t for t in types if t is not None]
        if op in {"AND", "OR", "NOT"}:
            for i, t in enumerate(concrete):
                if not BOOL.accepts(t):
                    self._issue("TYPE_MISMATCH", f"{op} 只接受 boolean，收到 {t.kind}", f"{path}.args[{i}]")
            return BOOL
        if op in {"IN", "NOT_IN"}:
            left, right = concrete
            if right.kind != "array":
                self._issue("TYPE_MISMATCH", f"{op} 右侧必须是数组，收到 {right.kind}", f"{path}.args[1]")
            elif right.item_type and not right.item_type.accepts(left):
                self._issue("TYPE_MISMATCH", f"{op} 左值类型 {left.kind} 与数组元素类型 {right.item_type.kind} 不兼容", path)
            return BOOL
        comparable = concrete[0]
        for i, t in enumerate(concrete[1:], 1):
            if not comparable.accepts(t):
                self._issue("TYPE_MISMATCH", f"{op} 参数类型不兼容: {comparable.kind} 与 {t.kind}", f"{path}.args[{i}]")
        if op in {"GT", "GTE", "LT", "LTE", "BETWEEN"} and comparable.kind not in {"number", "integer", "string"}:
            self._issue("NOT_ORDERABLE", f"{op} 不支持 {comparable.kind} 类型", path)
        return BOOL

    def _validate_literal_bounds(self, value: Any, path: str, depth: int) -> bool:
        """Reject non-JSON values and oversized literals before persistence."""
        self._literal_count += 1
        if depth > self.max_depth:
            self._issue("LITERAL_TOO_DEEP", f"字面量嵌套深度超过 {self.max_depth}", path)
            return False
        if self._literal_count > self.max_nodes * 8:
            self._issue("LITERAL_TOO_LARGE", "字面量总节点数超过限制", path)
            return False
        if value is None or isinstance(value, (bool, int)):
            return True
        if isinstance(value, float):
            if not math.isfinite(value):
                self._issue("NON_FINITE_LITERAL", "数值字面量必须是有限数值", path)
                return False
            return True
        if isinstance(value, str):
            if len(value) > self.max_string_length:
                self._issue("STRING_LITERAL_TOO_LONG",
                            f"字符串字面量长度超过 {self.max_string_length}", path)
                return False
            return True
        if isinstance(value, (list, tuple)):
            if len(value) > self.max_collection_items:
                self._issue("COLLECTION_TOO_LARGE",
                            f"数组字面量元素数量超过 {self.max_collection_items}", path)
                return False
            return all(self._validate_literal_bounds(item, f"{path}[{i}]", depth + 1)
                       for i, item in enumerate(value))
        if isinstance(value, Mapping):
            if len(value) > self.max_collection_items:
                self._issue("COLLECTION_TOO_LARGE",
                            f"对象字面量字段数量超过 {self.max_collection_items}", path)
                return False
            for key, item in value.items():
                if not isinstance(key, str):
                    self._issue("INVALID_LITERAL_OBJECT_KEY", "对象字面量的键必须是字符串", path)
                    return False
                if len(key) > self.max_string_length:
                    self._issue("STRING_LITERAL_TOO_LONG",
                                f"对象键长度超过 {self.max_string_length}", path)
                    return False
                if not self._validate_literal_bounds(item, f"{path}.{key}", depth + 1):
                    return False
            return True
        self._issue("UNSUPPORTED_LITERAL_TYPE",
                    f"不支持的字面量类型: {type(value).__name__}", path)
        return False

    @staticmethod
    def _literal_type(value: Any) -> StaticType:
        if value is None: return NULL
        if isinstance(value, bool): return BOOL
        if isinstance(value, int): return StaticType("integer")
        if isinstance(value, float):
            if not math.isfinite(value):
                return ANY
            return NUMBER
        if isinstance(value, str): return STRING
        if isinstance(value, (list, tuple)):
            item_types = [ExpressionTypeChecker._literal_type(v) for v in value]
            item = item_types[0] if item_types and all(item_types[0].accepts(t) for t in item_types[1:]) else ANY
            return StaticType("array", item)
        if isinstance(value, Mapping): return StaticType("object")
        return ANY
