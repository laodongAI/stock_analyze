# -*- coding: utf-8 -*-
"""策略领域模型 v1：把选股、交易、组合和不可变版本分开表达。

该模块只定义领域契约与纯函数，不负责数据库写入、审批授权或交易执行。
旧 StrategySpec / fusion_strategy_version 在迁移完成前继续由原引擎读取。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
import hashlib
import json
from typing import Any, Mapping


class StrategyKind(str, Enum):
    SELECTION = "selection"
    TRADING = "trading"  # legacy compatibility
    BUY = "buy"
    SELL = "sell"
    RISK = "risk"
    COMBINATION = "combination"


class StrategyLifecycle(str, Enum):
    DRAFT = "draft"
    RESEARCH = "research"
    BACKTEST_VALIDATED = "backtest_validated"
    PAPER_VALIDATING = "paper_validating"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    DISABLED = "disabled"


@dataclass(frozen=True)
class StrategyDefinition:
    strategy_id: str
    name: str
    description: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.strategy_id.strip():
            raise ValueError("strategy_id不能为空")
        if not self.name.strip():
            raise ValueError("name不能为空")


@dataclass(frozen=True)
class SelectionStrategy(StrategyDefinition):
    """回答买什么：过滤、因子、评分和候选数量。"""
    universe: Mapping[str, Any] = field(default_factory=dict)
    filters: Mapping[str, Any] = field(default_factory=dict)
    factors: Mapping[str, Any] = field(default_factory=dict)
    ranking: Mapping[str, Any] = field(default_factory=dict)
    target_count: int = 10

    def __post_init__(self) -> None:
        super().__post_init__()
        if not 1 <= int(self.target_count) <= 500:
            raise ValueError("target_count必须在1到500之间")


@dataclass(frozen=True)
class TradingStrategy(StrategyDefinition):
    """回答何时买卖：入场、退出、仓位与风险规则。"""
    timeframe: str = "15m"
    entry: Mapping[str, Any] = field(default_factory=dict)
    exit: Mapping[str, Any] = field(default_factory=dict)
    position: Mapping[str, Any] = field(default_factory=dict)
    risk: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class BuyStrategy(StrategyDefinition):
    """独立买入策略：只定义入场确认与建仓规则。"""
    timeframe: str = "15m"
    entry: Mapping[str, Any] = field(default_factory=dict)
    position: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SellStrategy(StrategyDefinition):
    """独立卖出策略：只定义退出、止盈止损与利润保护规则。"""
    timeframe: str = "15m"
    exit: Mapping[str, Any] = field(default_factory=dict)
    profit_protection: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RiskStrategy(StrategyDefinition):
    """独立风控策略：定义单笔、账户、流动性和异常状态约束。"""
    max_trade_loss_pct: float = 2.0
    max_single_position_pct: float = 15.0
    max_total_exposure_pct: float = 60.0
    max_drawdown_pct: float = 8.0
    rules: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        super().__post_init__()
        if not 0 < float(self.max_trade_loss_pct) <= 2.0:
            raise ValueError("max_trade_loss_pct必须大于0且不超过2%")
        if not 0 < float(self.max_single_position_pct) <= 100:
            raise ValueError("max_single_position_pct必须在0到100之间")
        if not 0 < float(self.max_total_exposure_pct) <= 100:
            raise ValueError("max_total_exposure_pct必须在0到100之间")
        if not 0 < float(self.max_drawdown_pct) <= 30:
            raise ValueError("max_drawdown_pct必须在0到30之间")


@dataclass(frozen=True)
class StrategyCombination(StrategyDefinition):
    """组合只引用精确策略版本，不内嵌可变策略定义。"""
    selection_strategy_id: str = ""
    selection_version: int = 0
    trading_strategy_id: str = ""
    trading_version: int = 0
    buy_strategy_id: str = ""
    buy_version: int = 0
    sell_strategy_id: str = ""
    sell_version: int = 0
    risk_strategy_id: str = ""
    risk_version: int = 0
    execution: Mapping[str, Any] = field(default_factory=dict)
    account: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        super().__post_init__()
        if not self.selection_strategy_id.strip() or self.selection_version < 1:
            raise ValueError("组合必须引用有效的选股策略版本")
        four_part = bool(self.buy_strategy_id or self.sell_strategy_id or self.risk_strategy_id)
        if four_part:
            refs = (
                (self.buy_strategy_id, self.buy_version, "买入"),
                (self.sell_strategy_id, self.sell_version, "卖出"),
                (self.risk_strategy_id, self.risk_version, "风控"),
            )
            for strategy_id, version, label in refs:
                if not strategy_id.strip() or int(version) < 1:
                    raise ValueError(f"组合必须引用有效的{label}策略版本")
        elif not self.trading_strategy_id.strip() or self.trading_version < 1:
            raise ValueError("旧版组合必须引用有效的交易策略版本")


@dataclass(frozen=True)
class StrategyVersion:
    """不可变快照；digest覆盖类型、定义、参数和版本，不覆盖运行时状态。"""
    strategy_id: str
    version: int
    kind: StrategyKind
    lifecycle: StrategyLifecycle
    definition: Mapping[str, Any]
    parameters: Mapping[str, Any] = field(default_factory=dict)
    parent_version: int | None = None
    schema_version: int = 1

    def __post_init__(self) -> None:
        if not self.strategy_id.strip():
            raise ValueError("strategy_id不能为空")
        if self.version < 1:
            raise ValueError("version必须大于0")
        if self.schema_version < 1:
            raise ValueError("schema_version必须大于0")
        if self.parent_version is not None and self.parent_version >= self.version:
            raise ValueError("parent_version必须小于当前version")

    def snapshot(self) -> dict[str, Any]:
        return {
            "strategy_id": self.strategy_id,
            "version": self.version,
            "kind": self.kind.value,
            "lifecycle": self.lifecycle.value,
            "definition": _canonical_value(self.definition),
            "parameters": _canonical_value(self.parameters),
            "parent_version": self.parent_version,
            "schema_version": self.schema_version,
        }

    @property
    def digest(self) -> str:
        payload = json.dumps(self.snapshot(), ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _canonical_value(value: Any) -> Any:
    """将映射递归规范化，确保摘要不受字典插入顺序影响。"""
    if isinstance(value, Mapping):
        return {str(key): _canonical_value(value[key]) for key in sorted(value, key=str)}
    if isinstance(value, (list, tuple)):
        return [_canonical_value(item) for item in value]
    if isinstance(value, Enum):
        return value.value
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError(f"策略快照包含不支持的值类型：{type(value).__name__}")


def version_from_legacy_fusion(item: Mapping[str, Any]) -> StrategyVersion:
    """将旧融合策略记录适配为领域快照；不写库、不更改原记录、不授予审批。"""
    strategy_id = str(item.get("strategy_id") or "").strip()
    version = int(item.get("version") or 0)
    if not strategy_id or version < 1:
        raise ValueError("旧融合策略缺少有效strategy_id/version")
    definition = {
        "name": str(item.get("name") or strategy_id),
        "description": str(item.get("description") or ""),
        "config": item.get("config") or {},
        "execution": item.get("execution") or {},
        "legacy_source": "fusion_strategy_version",
    }
    return StrategyVersion(
        strategy_id=strategy_id,
        version=version,
        kind=StrategyKind.TRADING,
        lifecycle=StrategyLifecycle.RESEARCH,
        definition=definition,
        parameters={},
    )
