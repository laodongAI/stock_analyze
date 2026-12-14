"""Built-in strategy nodes over the V2 point-in-time feature contract.

A node is a reusable, versioned decision primitive. Asset/timeframe selection is
carried by the feature snapshot, not hard-coded into duplicate node IDs. Nodes
are only published when the V1/V2 provider actually supplies the feature.
"""
from __future__ import annotations

from typing import Any, Mapping

from .node_registry import NodeDefinition, NodeRegistry, NodeResult

SUPPORTED_TIMEFRAMES = ("1m", "5m", "15m", "30m", "60m", "1d", "daily")

# key, title, category, unit, default threshold, warmup
_NUMERIC_FEATURES = (
    ("macd_dif", "MACD DIF", "momentum", "price", 0.0, 26),
    ("macd_dea", "MACD DEA", "momentum", "price", 0.0, 34),
    ("macd_hist", "MACD柱体", "momentum", "price", 0.0, 34),
    ("kdj_k", "KDJ-K", "momentum", "index", 50.0, 9),
    ("kdj_d", "KDJ-D", "momentum", "index", 50.0, 9),
    ("kdj_j", "KDJ-J", "momentum", "index", 20.0, 9),
    ("rsi", "RSI", "momentum", "index", 30.0, 15),
    ("atr", "ATR", "volatility", "price", 0.0, 14),
    ("volume_ratio", "成交量比", "volume", "ratio", 1.5, 20),
    ("change_pct", "涨跌幅", "price_action", "ratio", 0.0, 2),
    ("ma5", "MA5", "trend", "price", 0.0, 5),
    ("ma10", "MA10", "trend", "price", 0.0, 10),
    ("ma20", "MA20", "trend", "price", 0.0, 20),
    ("ema12", "EMA12", "trend", "price", 0.0, 12),
    ("ema26", "EMA26", "trend", "price", 0.0, 26),
    ("stock_bond_relative_strength", "正股相对转债强度", "stock_linkage", "ratio", 0.0, 2),
    ("bond_price", "可转债价格", "bond_fundamental", "", 100.0, 0),
    ("bond_amount", "可转债成交额", "liquidity", "CNY", 20000000.0, 0),
    ("premium_rate", "转股溢价率", "bond_valuation", "", 0.30, 0),
    ("stock_price", "正股价格", "stock_linkage", "", 0.0, 0),
    ("stock_chg", "正股涨跌幅", "stock_linkage", "", 0.0, 0),
    ("remaining_years", "剩余期限", "bond_lifecycle", "year", 1.0, 0),
)

# The same indicator contract is reusable across independently loaded assets.
# These are namespaced features, not aliases of the bond's indicator values.
_ASSET_INDICATOR_BASE = tuple(
    item for item in _NUMERIC_FEATURES
    if item[0] in {
        "macd_dif", "macd_dea", "macd_hist", "kdj_k", "kdj_d", "kdj_j",
        "rsi", "atr", "volume_ratio", "change_pct", "ma5", "ma10",
        "ma20", "ema12", "ema26",
    }
)
_NUMERIC_FEATURES = _NUMERIC_FEATURES + tuple(
    (prefix + "_" + key, asset_title + title, category, unit, threshold, warmup)
    for prefix, asset_title, category in (
        ("stock", "正股", "stock_technical"),
        ("index", "大盘指数", "market_regime"),
        ("sector", "行业板块", "sector_analysis"),
    )
    for key, title, _, unit, threshold, warmup in _ASSET_INDICATOR_BASE
)


def _threshold_node(*, feature_key: str, title: str, category: str,
                    comparison: str, unit: str, default_threshold: float,
                    warmup_bars: int = 0) -> NodeDefinition:
    def evaluate(features: Mapping[str, Any], params: Mapping[str, Any]) -> NodeResult:
        raw = features.get(feature_key)
        threshold = params.get("threshold", default_threshold)
        if raw is None:
            return NodeResult(matched=None, reason_code="INPUT_MISSING",
                              reason=f"缺少特征: {feature_key}", data_quality="missing",
                              evidence={"feature": feature_key})
        try:
            actual, expected = float(raw), float(threshold)
        except (TypeError, ValueError, OverflowError):
            return NodeResult(matched=None, reason_code="INPUT_INVALID",
                              reason=f"特征或阈值不是数值: {feature_key}", data_quality="invalid",
                              evidence={"actual": raw, "threshold": threshold})
        if not __import__("math").isfinite(actual) or not __import__("math").isfinite(expected):
            return NodeResult(matched=None, reason_code="INPUT_INVALID",
                              reason=f"特征或阈值不是有限数值: {feature_key}", data_quality="invalid")
        matched = actual > expected if comparison == "GT" else actual < expected
        return NodeResult(
            value=actual, matched=matched,
            reason_code="MATCH" if matched else "NOT_MATCH",
            reason=f"{feature_key}={actual:g} {'>' if comparison == 'GT' else '<'} {expected:g}",
            observed_at=str(features.get("bar_timestamp") or "") or None,
            timeframe=str(features.get("timeframe") or "") or None,
            evidence={"feature": feature_key, "actual": actual, "threshold": expected,
                      "unit": unit or None, "comparison": comparison},
        )

    return NodeDefinition(
        node_id=f"indicator.{feature_key}.{comparison.lower()}",
        version=1, title=f"{title}{'大于' if comparison == 'GT' else '小于'}阈值",
        category=category,
        parameter_schema={"type": "object", "properties": {
            "threshold": {"type": "number", "default": default_threshold}},
            "additionalProperties": False},
        output_type="boolean", evaluator=evaluate,
        description=f"对已完成Bar特征 {feature_key} 执行 {comparison} 比较；阈值单位为 {unit}。",
        required_timeframes=SUPPORTED_TIMEFRAMES,
        required_features=(feature_key,),
        feature_input_types={feature_key: "number"},
        warmup_bars=warmup_bars, input_units=({feature_key: unit} if unit else {}),
        output_unit="boolean", missing_policy="unknown",
        quality_requirements=("completed_bar", "fresh_feature", "warmup_complete")
            if warmup_bars else ("completed_bar", "fresh_feature"),
        pure=True, status="published", tags=(category, "技术指标", "阈值条件"),
        formula=f"{feature_key} {comparison} threshold",
        examples=({"features": {feature_key: default_threshold + (0.1 if comparison == "GT" else -0.1)},
                   "params": {"threshold": default_threshold}},),
    )


def _boolean_node(feature_key: str, title: str, category: str, expected: bool) -> NodeDefinition:
    def evaluate(features: Mapping[str, Any], params: Mapping[str, Any]) -> NodeResult:
        value = features.get(feature_key)
        if not isinstance(value, bool):
            return NodeResult(matched=None, reason_code="INPUT_MISSING",
                              reason=f"缺少有效布尔特征: {feature_key}", data_quality="missing")
        return NodeResult(value=value, matched=value is expected,
                          reason_code="MATCH" if value is expected else "NOT_MATCH",
                          reason=f"{title}: {value}")
    return NodeDefinition(
        node_id=f"status.{feature_key}.is_{str(expected).lower()}", version=1,
        title=f"{title}{'为是' if expected else '为否'}", category=category,
        parameter_schema={"type": "object", "properties": {}, "additionalProperties": False},
        output_type="boolean", evaluator=evaluate,
        description=f"检查已按 as_of 对齐的 {title} 状态。",
        required_timeframes=SUPPORTED_TIMEFRAMES, required_features=(feature_key,),
        feature_input_types={feature_key: "boolean"}, output_unit="boolean",
        missing_policy="unknown", quality_requirements=("completed_bar", "fresh_feature"),
        pure=True, status="published", tags=(category, "状态过滤"),
        formula=f"{feature_key} is {expected}",
    )


def _cross_node(*, left_key: str, right_key: str, direction: str,
                title: str, category: str, unit: str, warmup_bars: int) -> NodeDefinition:
    previous_left, previous_right = f"prev_{left_key}", f"prev_{right_key}"
    keys = (previous_left, previous_right, left_key, right_key)

    def evaluate(features: Mapping[str, Any], params: Mapping[str, Any]) -> NodeResult:
        try:
            prev_left, prev_right, current_left, current_right = (
                float(features[key]) for key in keys
            )
        except (KeyError, TypeError, ValueError, OverflowError):
            return NodeResult(matched=None, reason_code="INPUT_MISSING",
                              reason=f"{title}缺少当前/前一根已完成Bar指标", data_quality="missing")
        import math
        if not all(math.isfinite(value) for value in (prev_left, prev_right, current_left, current_right)):
            return NodeResult(matched=None, reason_code="INPUT_INVALID",
                              reason=f"{title}输入不是有限数值", data_quality="invalid")
        matched = (prev_left <= prev_right and current_left > current_right
                   if direction == "cross_up"
                   else prev_left >= prev_right and current_left < current_right)
        return NodeResult(
            value=current_left - current_right, matched=matched,
            reason_code="CROSS" if matched else "NO_CROSS",
            reason=f"{title}{'发生上穿' if direction == 'cross_up' else '发生下穿'}"
                   if matched else f"{title}未形成确认交叉",
            observed_at=str(features.get("bar_timestamp") or "") or None,
            timeframe=str(features.get("timeframe") or "") or None,
            evidence={"previous_left": prev_left, "previous_right": prev_right,
                      "current_left": current_left, "current_right": current_right,
                      "direction": direction, "unit": unit},
        )

    return NodeDefinition(
        node_id=f"series.{left_key}.{direction}.{right_key}", version=1,
        title=f"{title}{'金叉/上穿' if direction == 'cross_up' else '死叉/下穿'}",
        category=category,
        parameter_schema={"type": "object", "properties": {}, "additionalProperties": False},
        output_type="boolean", evaluator=evaluate,
        description="仅比较当前已完成Bar与前一根已完成Bar，不读取未来数据。",
        required_timeframes=SUPPORTED_TIMEFRAMES, required_features=keys,
        feature_input_types={key: "number" for key in keys},
        input_units={key: unit for key in keys}, warmup_bars=warmup_bars,
        output_unit="boolean", missing_policy="unknown",
        quality_requirements=("completed_bar", "fresh_feature", "warmup_complete"),
        pure=True, status="published", tags=(category, "交叉", "时间序列"),
        formula=f"{previous_left} <=/>= {previous_right} then {left_key} >/< {right_key}",
    )


def _slope_node(*, feature_key: str, direction: str, title: str,
                category: str, unit: str, warmup_bars: int) -> NodeDefinition:
    previous_key = f"prev_{feature_key}"

    def evaluate(features: Mapping[str, Any], params: Mapping[str, Any]) -> NodeResult:
        try:
            previous, current = float(features[previous_key]), float(features[feature_key])
        except (KeyError, TypeError, ValueError, OverflowError):
            return NodeResult(matched=None, reason_code="INPUT_MISSING",
                              reason=f"{title}缺少当前/前一根Bar指标", data_quality="missing")
        import math
        if not math.isfinite(previous) or not math.isfinite(current):
            return NodeResult(matched=None, reason_code="INPUT_INVALID",
                              reason=f"{title}输入不是有限数值", data_quality="invalid")
        matched = current > previous if direction == "rising" else current < previous
        return NodeResult(
            value=current - previous, matched=matched,
            reason_code="RISING" if matched and direction == "rising" else
                        "FALLING" if matched else "NO_SLOPE_MATCH",
            reason=f"{title}{'上升' if direction == 'rising' else '下降'}"
                   if matched else f"{title}未满足方向条件",
            observed_at=str(features.get("bar_timestamp") or "") or None,
            timeframe=str(features.get("timeframe") or "") or None,
            evidence={"previous": previous, "current": current, "unit": unit},
        )

    return NodeDefinition(
        node_id=f"series.{feature_key}.{direction}", version=1,
        title=f"{title}{'上升' if direction == 'rising' else '下降'}",
        category=category,
        parameter_schema={"type": "object", "properties": {}, "additionalProperties": False},
        output_type="boolean", evaluator=evaluate,
        description="比较当前与前一根已完成Bar指标值，不读取未来数据。",
        required_timeframes=SUPPORTED_TIMEFRAMES,
        required_features=(previous_key, feature_key),
        feature_input_types={previous_key: "number", feature_key: "number"},
        input_units={previous_key: unit, feature_key: unit}, warmup_bars=warmup_bars,
        output_unit="boolean", missing_policy="unknown",
        quality_requirements=("completed_bar", "fresh_feature", "warmup_complete"),
        pure=True, status="published", tags=(category, "斜率", "时间序列"),
        formula=f"{feature_key} {'>' if direction == 'rising' else '<'} {previous_key}",
    )


def build_builtin_registry() -> NodeRegistry:
    registry = NodeRegistry()
    for feature_key, title, category, unit, threshold, warmup in _NUMERIC_FEATURES:
        for comparison in ("GT", "LT"):
            registry.register(_threshold_node(
                feature_key=feature_key, title=title, category=category,
                comparison=comparison, unit=unit, default_threshold=threshold,
                warmup_bars=warmup,
            ))
    registry.register(_boolean_node("is_suspended", "停牌状态", "bond_lifecycle", True))
    registry.register(_boolean_node("is_suspended", "停牌状态", "bond_lifecycle", False))
    registry.register(_boolean_node("is_redeem_risk", "强赎风险", "bond_lifecycle", True))
    registry.register(_boolean_node("is_redeem_risk", "强赎风险", "bond_lifecycle", False))

    cross_specs = []
    for prefix, category, asset_title in (
        ("", "momentum", "可转债"),
        ("stock_", "stock_technical", "正股"),
        ("index_", "market_regime", "大盘指数"),
        ("sector_", "sector_analysis", "行业板块"),
    ):
        cross_specs.extend((
            (prefix + "macd_dif", prefix + "macd_dea", "MACD", category, "price", 34),
            (prefix + "kdj_k", prefix + "kdj_d", "KDJ", category, "index", 9),
        ))
        for left, right, label, node_category, unit, warmup in cross_specs[-2:]:
            for direction in ("cross_up", "cross_down"):
                registry.register(_cross_node(
                    left_key=left, right_key=right, direction=direction,
                    title=f"{asset_title}{label}", category=node_category,
                    unit=unit, warmup_bars=warmup,
                ))

    slope_specs = (
        ("macd_hist", "MACD柱体", "momentum", "price", 34),
        ("kdj_j", "KDJ-J", "momentum", "index", 9),
        ("rsi", "RSI", "momentum", "index", 15),
        ("volume_ratio", "成交量比", "volume", "ratio", 20),
    )
    for prefix, category, asset_title in (
        ("", "momentum", "可转债"),
        ("stock_", "stock_technical", "正股"),
        ("index_", "market_regime", "大盘指数"),
        ("sector_", "sector_analysis", "行业板块"),
    ):
        for key, label, base_category, unit, warmup in slope_specs:
            node_category = base_category if not prefix else category
            for direction in ("rising", "falling"):
                registry.register(_slope_node(
                    feature_key=prefix + key, direction=direction,
                    title=f"{asset_title}{label}", category=node_category,
                    unit=unit, warmup_bars=warmup,
                ))
    return registry


BUILTIN_NODE_REGISTRY = build_builtin_registry()
