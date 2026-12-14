# -*- coding: utf-8 -*-
"""策略集预设：选债规则 + 分批买卖规则 + 账户风控，组装成不可变版本。

每个策略集对应一条或几条盘面规律；版本内容是纯数据（JSON），
自动迭代生成的后续版本与本文件的 v1 结构完全一致。
本模块只做定义与序列化，不启用模拟、不产生任何委托。
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

from .strategy_set_rules import RuleParams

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


def _set(strategy_id: str, name: str, description: str, regularities: str,
         rules: dict[str, Any], weights: dict[str, float], **extra: Any) -> StrategySet:
    selection = {k: extra.pop(k) for k in list(extra) if k in ("pool_size", "min_amount", "min_hist_days")}
    account = {k: v for k, v in extra.items() if k in AccountParams.__dataclass_fields__}
    return StrategySet(
        strategy_id=strategy_id, name=name, description=description, regularities=regularities,
        rules=RuleParams().with_overrides(**{**_STYLE_DEFAULTS.get(strategy_id, {}), **rules}),
        selection=SelectionParams(weights=dict(weights), **selection),
        account=AccountParams(**account))


# 各建仓样式的固定缺省（不属于自动调参范围）
_STYLE_DEFAULTS: dict[str, dict[str, Any]] = {
    "rs_node_kdj": {"entry_style": "kdj_node"},
    "rs_panic_rebound": {"entry_style": "panic_rebound", "entry_phases": ("AT", "POST"),
                         "max_hold_bars": 12, "stop_loss_pct": 0.012,
                         "tranches": ((0.30, "试探"), (0.30, "加仓"), (0.40, "满仓"))},
    "rs_ma_breakout": {"entry_style": "ma_breakout", "entry_phases": ("AT", "POST"),
                       "max_hold_bars": 36, "stop_loss_pct": 0.018},
    "rs_relative_strength": {"entry_style": "relative_strength", "gate_mode": "relaxed",
                             "exit_on_index_green": "off", "max_hold_bars": 18},
    "rs_intraday_habit": {"entry_style": "intraday_habit"},
    "rs_growth_sync": {"entry_style": "growth_sync", "entry_phases": ("AT", "POST"),
                       "gate_mode": "red_volume", "max_hold_bars": 18},
}

PRESETS: tuple[StrategySet, ...] = (
    _set("rs_node_kdj", "节点KDJ底拐分批", "核心套路：在15分钟节点前后5分钟内，15分钟KDJ快到底部即开始试探，"
        "拐头放量加仓，正股走强且站上均线后加满；顶拐+5分钟MACD绿柱+破前低清仓。", "规律3、规律1",
        rules={}, weights={"sel_amount5": 0.30, "sel_above_ratio": 0.25, "pd_rs": 0.15,
                           "pd_support_ratio": 0.15, "pd_pm_rebound_streak": 0.05, "pd_path_sim": 0.10},
        pool_size=8),
    _set("rs_panic_rebound", "放量暴跌反抽", "15分钟放量暴跌后，观察该K线收尾时KDJ是否到底开始反抽，"
        "到底即试探，5分钟放量收复暴跌K线中点加仓；持仓周期短、出手频率高。", "规律2",
        rules={}, weights={"sel_amount5": 0.50, "sel_above_ratio": 0.20, "pd_support_ratio": 0.20,
                           "pd_rs": 0.10},
        pool_size=10),
    _set("rs_ma_breakout", "均线之上突破", "真正上涨的转债在均线下方时间很短：选近两日大部分时间站在15分钟MA20之上的券，"
        "在节点处放量突破近8根15分钟高点或回踩MA5不破时建仓。", "规律1",
        rules={}, weights={"sel_above_ratio": 0.45, "sel_amount5": 0.25, "pd_rs": 0.20,
                           "pd_support_ratio": 0.10},
        pool_size=8),
    _set("rs_relative_strength", "逆势抗跌", "大盘下跌时转债跟着跌但不破前一根15分钟低点（破了也在收尾拉回），"
        "等指数5分钟MACD翻红时买入。", "规律4、规律5",
        rules={}, weights={"pd_rs": 0.40, "pd_support_ratio": 0.40, "sel_amount5": 0.20},
        pool_size=8),
    _set("rs_intraday_habit", "日内习惯复现", "按前一日的日内习惯执行：前一日低点时刻前后逢低、前一日午后反弹则13:00~13:45买入、"
        "前一日高点时段与10:30~11:00高点减仓、前一日尾盘杀跌则提前离场。", "规律6、7、8、9",
        rules={}, weights={"pd_pm_rebound_streak": 0.30, "pd_path_sim": 0.30, "sel_amount5": 0.30,
                           "pd_rs": 0.10},
        pool_size=8),
    _set("rs_growth_sync", "创业板红区放量同步", "创业板指15分钟MACD进入红区且放量的节点，选正股强势联动的转债，"
        "节点后首根5分钟放量上攻时建仓。", "规律10",
        rules={}, weights={"pd_rs": 0.30, "sel_amount5": 0.30, "sel_above_ratio": 0.20,
                           "pd_support_ratio": 0.20},
        pool_size=8),
)
PRESET_BY_ID: dict[str, StrategySet] = {item.strategy_id: item for item in PRESETS}


def preset(strategy_id: str) -> StrategySet:
    if strategy_id not in PRESET_BY_ID:
        raise ValueError(f"未知策略集：{strategy_id}")
    return PRESET_BY_ID[strategy_id]


def ensure_presets() -> dict:
    """幂等写入6套策略集的 v1。

    首次创建时默认"启用实时模拟 + 设为主力"（用户要求策略集自动在模拟中验证收益）；
    只影响 rs_* 模拟账本，之后被自动迭代或人工改动过的运行配置不会被这里重置。
    """
    from . import strategy_set_store

    created = []
    for item in PRESETS:
        if not strategy_set_store.get_version(item.strategy_id, 1):
            strategy_set_store.save_version(item, actor="preset", reason="内置预设首版",
                                            change_summary=[])
            created.append(item.strategy_id)
        if strategy_set_store.get_run_config(item.strategy_id, 1)["updated_at"] is None:
            strategy_set_store.set_run_config(item.strategy_id, 1, paper_enabled=True, is_active=True,
                                              updated_by="preset")
        else:
            strategy_set_store.ensure_run_config(item.strategy_id, 1)
    return {"created": created,
            "versions": [strategy_set_store.get_version(i.strategy_id, 1) for i in PRESETS]}
