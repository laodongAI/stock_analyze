"""Immutable V1 strategy-set domain models and serialization."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

from domains.strategy.legacy_strategy_set_rules import RuleParams

DEFINITION_VERSION = 1

@dataclass(frozen=True)
class SelectionParams:
    """选债：每日 09:45 用此前数据给候选券打分定池。"""

    pool_size: int = 8
    min_amount: float = 2e7          # 近5日成交额下限（元）
    min_hist_days: float = 3         # 至少有这么多天历史才会被评估
    weights: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class AccountParams:
    """独立模拟账户与成交假设；每个策略集版本一个账户。"""

    initial_cash: float = 1_000_000.0
    position_pct: float = 0.10       # 单券满仓目标 = 权益 × 该比例
    max_single_position_ratio: float = 0.15
    max_total_exposure: float = 0.60
    max_daily_loss_ratio: float = 0.03
    max_trade_risk_ratio: float = 0.02
    max_participation: float = 0.10  # 单根成交Bar的成交量参与率上限
    order_valid_minutes: int = 10    # 委托有效期，过期未成交部分撤销
    lot_size: int = 10


@dataclass(frozen=True)
class StrategySet:
    strategy_id: str
    name: str
    description: str
    regularities: str                # 对应的盘面规律编号
    rules: RuleParams
    selection: SelectionParams
    account: AccountParams

    def to_definition(self) -> dict[str, Any]:
        return json.loads(json.dumps({
            "definition_version": DEFINITION_VERSION,
            "strategy_id": self.strategy_id, "name": self.name,
            "description": self.description, "regularities": self.regularities,
            "rules": self.rules.to_dict(),
            "selection": {**asdict(self.selection)},
            "account": asdict(self.account),
        }, ensure_ascii=False, allow_nan=False))

    @staticmethod
    def from_definition(data: dict[str, Any]) -> "StrategySet":
        if int(data.get("definition_version") or 0) != DEFINITION_VERSION:
            raise ValueError(f"策略集定义版本不受支持：{data.get('definition_version')}")
        selection = dict(data.get("selection") or {})
        return StrategySet(
            strategy_id=str(data["strategy_id"]), name=str(data.get("name") or data["strategy_id"]),
            description=str(data.get("description") or ""),
            regularities=str(data.get("regularities") or ""),
            rules=RuleParams.from_dict(data.get("rules")),
            selection=SelectionParams(
                pool_size=int(selection.get("pool_size", 8)),
                min_amount=float(selection.get("min_amount", 2e7)),
                min_hist_days=float(selection.get("min_hist_days", 3)),
                weights={str(k): float(v) for k, v in (selection.get("weights") or {}).items()}),
            account=AccountParams(**{
                k: float(v) if k not in ("order_valid_minutes", "lot_size") else int(v)
                for k, v in (data.get("account") or asdict(AccountParams())).items()})
        )

    def with_rules(self, rules: RuleParams) -> "StrategySet":
        from dataclasses import replace
        return replace(self, rules=rules)

    def digest(self) -> str:
        return self.rules.digest()


__all__ = ["DEFINITION_VERSION", "SelectionParams", "AccountParams", "StrategySet"]
