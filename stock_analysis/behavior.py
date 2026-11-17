# -*- coding: utf-8 -*-
"""可转债波动规律引擎：规律注册、个券匹配与受控策略适配。

本模块只负责研究信号和策略参数建议，不生成订单、不调用行情接口。
历史画像匹配（fit）与当前条件触发（trigger）严格分离。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Mapping, Sequence


RULE_STATUSES = {"research", "validated", "deprecated"}
RULE_CATEGORIES = {
    "time", "price", "volume", "trend", "rebound", "equity_linkage", "failure"
}
OPERATORS = {"gt", "gte", "lt", "lte", "eq", "ne", "in", "not_in", "truthy"}


@dataclass(frozen=True)
class RuleCondition:
    """单个可解释条件。value 的单位由 feature 名称约定，比例统一使用小数。"""
    feature: str
    operator: str
    value: Any = None
    description: str = ""

    def __post_init__(self):
        if not self.feature:
            raise ValueError("规律条件必须指定 feature")
        if self.operator not in OPERATORS:
            raise ValueError(f"不支持的条件操作符：{self.operator}")


@dataclass(frozen=True)
class RuleSpec:
    """规律定义及其证据边界。"""
    rule_id: str
    name: str
    category: str
    description: str
    conditions: tuple[RuleCondition, ...]
    status: str = "research"
    version: int = 1
    min_samples: int = 30
    strategy_key: str | None = None
    priority: int = 50
    applicability: tuple[str, ...] = ()
    invalidation: tuple[str, ...] = ()
    parameter_overrides: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if not self.rule_id or not self.name:
            raise ValueError("规律必须有 rule_id 和 name")
        if self.category not in RULE_CATEGORIES:
            raise ValueError(f"未知规律类别：{self.category}")
        if self.status not in RULE_STATUSES:
            raise ValueError(f"未知规律状态：{self.status}")
        if self.version < 1 or self.min_samples < 1:
            raise ValueError("version 和 min_samples 必须为正整数")
        if not self.conditions:
            raise ValueError("规律至少需要一个条件")
        if self.status != "validated" and self.parameter_overrides:
            raise ValueError("只有已验证规律可以声明自动参数调整")


@dataclass(frozen=True)
class RuleEvidence:
    """某只转债在历史样本中对某规律的统计证据。"""
    sample_count: int
    match_rate: float | None = None
    expectancy: float | None = None
    last_observed: str | None = None
    market_regime: str | None = None

    def __post_init__(self):
        if self.sample_count < 0:
            raise ValueError("sample_count 不能为负数")
        if self.match_rate is not None and not 0 <= self.match_rate <= 1:
            raise ValueError("match_rate 必须在 0~1 之间")


@dataclass(frozen=True)
class RuleMatch:
    rule_id: str
    name: str
    category: str
    status: str
    feature_coverage: float
    historical_fit: str
    historical_sample_count: int
    historical_match_rate: float | None
    live_triggered: bool
    live_score: float
    matched_conditions: tuple[str, ...]
    missing_features: tuple[str, ...]
    failed_conditions: tuple[str, ...]
    strategy_key: str | None
    priority: int
    parameter_overrides: Mapping[str, Any]

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class StrategyPolicy:
    """策略参数允许范围；适配器只可在这些范围内调整。"""
    strategy_key: str
    parameter_bounds: Mapping[str, tuple[float, float]]


# 系统内置经验先以 research 状态登记。没有经过样本外验证前，绝不自动改参。
BUILTIN_RULES: tuple[RuleSpec, ...] = (
    RuleSpec(
        "time.opening_gap_fade", "早盘高开回落倾向", "time",
        "高开后早段回落的历史行为；必须结合该券自身时段画像验证。",
        (RuleCondition("opening_gap_pct", "gte", 0.01, "开盘跳空至少1%"),
         RuleCondition("return_first_15m", "lte", -0.003, "开盘15分钟回落至少0.3%")),
        min_samples=30, strategy_key="micro_vwap_reversion",
        applicability=("高流动性", "非极端单边上涨"),
        invalidation=("开盘后持续放量创新高", "回落未发生"),
    ),
    RuleSpec(
        "price.opening_reclaim_second_bounce", "开盘价收复后的二次反弹",
        "price", "先下跌，随后收复开盘价并创新高，回撤守住前浪低点后观察二次反弹。",
        (RuleCondition("first_15m_return", "lt", 0, "开盘15分钟先下跌"),
         RuleCondition("reclaimed_open", "truthy", None, "价格重新站上开盘价"),
         RuleCondition("made_morning_high", "truthy", None, "反弹突破早盘高点"),
         RuleCondition("pullback_holds_swing_low", "truthy", None, "回撤未破前浪低点")),
        min_samples=30, strategy_key="swing_low",
        invalidation=("回撤跌破前浪低点", "反弹量能持续萎缩"),
    ),
    RuleSpec(
        "trend.higher_highs_higher_lows", "高点低点逐浪抬高",
        "trend", "确认的波峰和波谷持续抬高，描述上涨结构而非预测下一根K线。",
        (RuleCondition("swing_highs_rising", "truthy", None, "确认波峰逐步抬高"),
         RuleCondition("swing_lows_rising", "truthy", None, "确认波谷逐步抬高")),
        min_samples=30, strategy_key="daily_vol_breakout",
        invalidation=("有效跌破前一确认波谷",),
    ),
    RuleSpec(
        "failure.lower_highs_lower_lows", "反弹不过前高的震荡下跌",
        "failure", "低点下移、反弹高点下移，MACD方向向下时识别下跌延续风险。",
        (RuleCondition("swing_lows_falling", "truthy", None, "确认波谷逐步降低"),
         RuleCondition("swing_highs_falling", "truthy", None, "确认波峰逐步降低"),
         RuleCondition("macd_direction", "eq", "down", "MACD方向向下")),
        min_samples=30, strategy_key=None,
        invalidation=("重新突破前一确认反弹高点",),
    ),
    RuleSpec(
        "rebound.oversold_volume_recovery", "超跌后的量能恢复反弹",
        "rebound", "KDJ超卖后观察拐头、MACD变化和反弹量能，单一KDJ低位不构成买点。",
        (RuleCondition("kdj_oversold", "truthy", None, "KDJ进入超卖区"),
         RuleCondition("kdj_turn_up", "truthy", None, "KDJ形成向上拐头"),
         RuleCondition("rebound_volume_ratio", "gte", 1.2, "反弹量能较基准放大")),
        min_samples=30, strategy_key="swing_low",
        invalidation=("反弹量能未恢复", "再次跌破确认低点"),
    ),
    RuleSpec(
        "rebound.second_bottom_confirmation", "下跌顿挫后的二次探底确认",
        "rebound",
        "下跌中短暂停顿不视为反转；等待二次探底，结合量能收缩、KDJ超卖、MACD拐头、正股反弹和左侧阻力空间评估反弹机会。",
        (RuleCondition("downtrend_pause_without_reversal", "truthy", None, "下跌中出现顿挫但尚未确认反转"),
         RuleCondition("second_bottom_confirmed", "truthy", None, "二次探底结构得到确认"),
         RuleCondition("second_test_volume_ratio", "lte", 1.0, "二次探底量能不高于前一基准"),
         RuleCondition("kdj_oversold", "truthy", None, "KDJ进入超卖区"),
         RuleCondition("macd_turn_up", "truthy", None, "MACD出现向上拐头"),
         RuleCondition("equity_rebound_trend", "truthy", None, "正股出现反弹趋势"),
         RuleCondition("upside_to_left_resistance_pct", "gte", 0.015, "至左侧阻力仍有至少1.5%空间")),
        min_samples=40, strategy_key="swing_low", priority=75,
        applicability=("下跌或震荡市", "有足够分钟成交量数据"),
        invalidation=("二次探底有效跌破前低", "正股反弹趋势破坏", "左侧阻力空间不足"),
    ),
    RuleSpec(
        "failure.bond_weak_vs_equity_reversal", "正股反弹时转债弱跟随并快速转弱",
        "failure",
        "正股反弹时转债相对强度落后，正股一回落转债便快速下跌，识别弱势跟随券并从候选交易池排除。",
        (RuleCondition("bond_relative_strength_vs_equity", "lt", 0, "转债相对正股表现偏弱"),
         RuleCondition("bond_dumps_on_equity_reversal", "truthy", None, "正股回头时转债快速砸盘")),
        min_samples=30, strategy_key=None, priority=95,
        applicability=("正股出现可识别反弹及回撤样本",),
        invalidation=("转债相对强度持续修复", "正股回撤时转债不再加速下跌"),
    ),
    RuleSpec(
        "trend.ma_hold_with_market_rebound", "均线承接与大盘共振反弹",
        "trend",
        "转债价格在关键均线附近获得承接，同时指数KDJ、MACD进入偏强区并出现反弹加速，观察短线共振机会。",
        (RuleCondition("bond_holds_intraday_ma", "truthy", None, "转债回踩关键均线未有效跌破"),
         RuleCondition("index_kdj_rebound", "truthy", None, "大盘KDJ由低位向上"),
         RuleCondition("index_macd_red_zone", "truthy", None, "大盘MACD进入红区"),
         RuleCondition("bond_rebound_acceleration", "truthy", None, "转债出现快速反弹加速")),
        min_samples=40, strategy_key="swing_low", priority=70,
        applicability=("指数分钟指标可用", "转债成交活跃"),
        invalidation=("转债有效跌破关键均线", "指数反弹失败", "转债反弹量价背离"),
    ),
    RuleSpec(
        "equity.momentum_impulse", "正股放量加速传导",
        "equity_linkage", "正股MACD向上、放量加速且转债同步确认时观察联动机会。",
        (RuleCondition("equity_macd_direction", "eq", "up", "正股MACD方向向上"),
         RuleCondition("equity_volume_ratio", "gte", 1.5, "正股成交量放大"),
         RuleCondition("equity_acceleration", "truthy", None, "正股上涨加速"),
         RuleCondition("bond_confirms_equity", "truthy", None, "转债同步确认")),
        min_samples=30, strategy_key="daily_vol_breakout",
        invalidation=("正股与转债走势背离", "转债接近左侧强阻力且量能衰减"),
    ),
)


def builtin_rule_registry() -> dict[str, RuleSpec]:
    """返回内置规律注册表副本。"""
    return {rule.rule_id: rule for rule in BUILTIN_RULES}


def _evaluate(condition: RuleCondition, features: Mapping[str, Any]) -> bool | None:
    """返回 True/False；缺字段、None 或不可比较时返回 None。"""
    if condition.feature not in features or features[condition.feature] is None:
        return None
    actual = features[condition.feature]
    expected = condition.value
    try:
        if condition.operator == "gt":
            return actual > expected
        if condition.operator == "gte":
            return actual >= expected
        if condition.operator == "lt":
            return actual < expected
        if condition.operator == "lte":
            return actual <= expected
        if condition.operator == "eq":
            return actual == expected
        if condition.operator == "ne":
            return actual != expected
        if condition.operator == "in":
            return actual in expected
        if condition.operator == "not_in":
            return actual not in expected
        if condition.operator == "truthy":
            return bool(actual)
    except (TypeError, ValueError):
        return None
    return None


def match_rule(
    rule: RuleSpec,
    features: Mapping[str, Any],
    evidence: RuleEvidence | None = None,
) -> RuleMatch:
    """匹配单条规律；缺失特征不会被当成通过，也不会被填成中性值。"""
    evidence = evidence or RuleEvidence(sample_count=0)
    matched, missing, failed = [], [], []
    for condition in rule.conditions:
        result = _evaluate(condition, features)
        label = condition.description or condition.feature
        if result is True:
            matched.append(label)
        elif result is False:
            failed.append(label)
        else:
            missing.append(condition.feature)

    total = len(rule.conditions)
    coverage = (total - len(missing)) / total
    live_score = len(matched) / total
    triggered = not missing and not failed and len(matched) == total

    if evidence.sample_count < rule.min_samples or evidence.match_rate is None:
        historical_fit = "insufficient"
    elif evidence.match_rate >= 0.70:
        historical_fit = "strong"
    elif evidence.match_rate >= 0.55:
        historical_fit = "moderate"
    else:
        historical_fit = "weak"

    return RuleMatch(
        rule_id=rule.rule_id,
        name=rule.name,
        category=rule.category,
        status=rule.status,
        feature_coverage=round(coverage, 4),
        historical_fit=historical_fit,
        historical_sample_count=evidence.sample_count,
        historical_match_rate=evidence.match_rate,
        live_triggered=triggered,
        live_score=round(live_score, 4),
        matched_conditions=tuple(matched),
        missing_features=tuple(missing),
        failed_conditions=tuple(failed),
        strategy_key=rule.strategy_key,
        priority=rule.priority,
        parameter_overrides=dict(rule.parameter_overrides),
    )


def match_rules(
    rules: Sequence[RuleSpec],
    features: Mapping[str, Any],
    evidence_by_rule: Mapping[str, RuleEvidence] | None = None,
) -> list[RuleMatch]:
    """批量匹配，优先展示当前触发且历史证据充分的规律。"""
    evidence_by_rule = evidence_by_rule or {}
    matches = [
        match_rule(rule, features, evidence_by_rule.get(rule.rule_id))
        for rule in rules
    ]
    return sorted(
        matches,
        key=lambda item: (
            item.live_triggered,
            item.historical_fit in {"strong", "moderate"},
            item.priority,
            item.rule_id,
        ),
        reverse=True,
    )


def adapt_strategy(
    matches: Sequence[RuleMatch],
    current_params: Mapping[str, Mapping[str, Any]],
    policies: Mapping[str, StrategyPolicy],
) -> dict:
    """根据已验证且实时触发的规律生成策略/参数建议，不执行交易。

    同一参数被多条规律建议时，按 priority 高者优先；相同优先级按 rule_id 稳定排序。
    只有策略白名单内且数值落在边界内的参数才会被调整；越界建议直接拒绝。
    """
    candidates = []
    rejected = []
    for item in matches:
        if not item.live_triggered:
            continue
        if item.status != "validated":
            rejected.append({"rule_id": item.rule_id, "reason": "规律尚未通过验证"})
            continue
        if item.historical_fit not in {"strong", "moderate"}:
            rejected.append({
                "rule_id": item.rule_id,
                "reason": "该转债历史适配证据不足或偏弱，禁止自动调整",
            })
            continue
        if not item.strategy_key:
            rejected.append({"rule_id": item.rule_id, "reason": "规律未绑定交易策略"})
            continue
        candidates.append(item)

    recommendations: dict[str, dict] = {}
    claimed_parameters: set[tuple[str, str]] = set()
    applied = []
    for item in sorted(candidates, key=lambda x: (-x.priority, x.rule_id)):
        policy = policies.get(item.strategy_key)
        if policy is None:
            rejected.append({"rule_id": item.rule_id, "reason": "策略未配置参数边界"})
            continue
        params = recommendations.setdefault(
            item.strategy_key, dict(current_params.get(item.strategy_key, {}))
        )
        changes = {}
        for name, value in item.parameter_overrides.items():
            key = (item.strategy_key, name)
            bounds = policy.parameter_bounds.get(name)
            if bounds is None:
                rejected.append({
                    "rule_id": item.rule_id,
                    "parameter": name,
                    "reason": "参数不在策略白名单中",
                })
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                rejected.append({
                    "rule_id": item.rule_id,
                    "parameter": name,
                    "reason": "自动调整仅接受数值参数",
                })
                continue
            low, high = bounds
            if not low <= float(value) <= high:
                rejected.append({
                    "rule_id": item.rule_id,
                    "parameter": name,
                    "reason": f"参数超出允许范围[{low}, {high}]",
                })
                continue
            if key in claimed_parameters:
                rejected.append({
                    "rule_id": item.rule_id,
                    "parameter": name,
                    "reason": "较高优先级规律已提供该参数建议",
                })
                continue
            claimed_parameters.add(key)
            if params.get(name) != value:
                params[name] = value
                changes[name] = {"from": current_params.get(item.strategy_key, {}).get(name),
                                 "to": value}
        applied.append({
            "rule_id": item.rule_id,
            "strategy_key": item.strategy_key,
            "action": "adjust_parameters" if changes else "select_strategy",
            "parameter_changes": changes,
        })

    return {
        "recommendations": recommendations,
        "applied_rules": applied,
        "rejected_rules": rejected,
        "auto_parameter_changes": any(
            item["parameter_changes"] for item in applied
        ),
        "requires_backtest": True,
        "execution_allowed": False,
    }


def registry_payload(rules: Sequence[RuleSpec] | None = None) -> dict:
    """面向 API/前端的规律定义，不包含个券历史统计或实时行情。"""
    from dataclasses import asdict

    items = []
    for rule in (rules if rules is not None else BUILTIN_RULES):
        item = asdict(rule)
        item["conditions"] = [asdict(condition) for condition in rule.conditions]
        item["parameter_overrides"] = dict(rule.parameter_overrides)
        items.append(item)
    return {
        "rules": items,
        "summary": {
            "total": len(items),
            "research": sum(item["status"] == "research" for item in items),
            "validated": sum(item["status"] == "validated" for item in items),
            "deprecated": sum(item["status"] == "deprecated" for item in items),
        },
        "capabilities": {
            "history_profile": False,
            "realtime_matching": False,
            "automatic_parameter_changes": False,
            "order_execution": False,
        },
    }
