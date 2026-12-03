# -*- coding: utf-8 -*-
"""内置可转债研究策略模板。模板只创建不可变策略定义，不自动批准交易权限。"""
from __future__ import annotations

from . import store

PRESETS = [
    {
        "strategy_id": "bond_oversold_v1",
        "name": "超跌企稳反弹",
        "description": "捕捉短期超跌后MACD/KDJ拐头、缩量企稳并重新放量的反弹；严格使用下一可执行Bar成交。",
        "config": {
            "dimensions": {
                "momentum": {"mode": "any", "conditions": ["macd_turn_up", "kdj_turn_up", "kdj_oversold"]},
                "volume": {"mode": "any", "conditions": ["volume_dry", "volume_surge"]},
                "price_action": ["ret3_down"],
                "stock_linkage": {"mode": "any", "conditions": ["stock_bond_aligned_up", "bond_outperforming_stock_while_stock_rising"]},
            },
            "required_dimensions": ["momentum", "price_action"],
            "weights": {"momentum": 0.45, "volume": 0.15, "price_action": 0.2, "stock_linkage": 0.2},
            "min_score": 0.5,
            "exit": {"mode": "any", "conditions": ["macd_bear", "ma20_falling"]},
        },
        "execution": {"cash": 100000, "stop_loss": 0.02, "stop_loss_pct": 0.02, "take_profit": 0.05, "max_hold_bars": 8, "paper_quantity": 500, "intraday_only": True},
    },
    {
        "strategy_id": "bond_trend_accel",
        "name": "多周期趋势加速",
        "description": "优先15分钟趋势向上、MACD多头、均线抬升，结合5分钟动量和量能加速。",
        "config": {
            "dimensions": {
                "trend": {"mode": "all", "conditions": ["ma20_above", "ma20_rising"]},
                "momentum": {"mode": "all", "conditions": ["macd_bull", "macd_turn_up"]},
                "volume": ["volume_surge"],
                "price_action": ["ret3_up"],
            },
            "required_dimensions": ["trend", "momentum"],
            "weights": {"trend": 0.35, "momentum": 0.35, "volume": 0.2, "price_action": 0.1},
            "min_score": 0.6,
            "exit": {"mode": "any", "conditions": ["macd_bear", "ma20_falling"]},
        },
        "execution": {"cash": 100000, "stop_loss": 0.02, "stop_loss_pct": 0.02, "take_profit": 0.06, "max_hold_bars": 12, "paper_quantity": 500, "intraday_only": True},
    },
    {
        "strategy_id": "bond_open_strength",
        "name": "开盘强势震荡",
        "description": "以开盘后首段强弱、量价配合及短线趋势为核心，避开高开后持续走弱的标的。",
        "config": {
            "dimensions": {
                "trend": ["ma20_above"],
                "momentum": {"mode": "any", "conditions": ["macd_bull", "macd_turn_up"]},
                "volume": ["volume_surge"],
                "price_action": ["ret3_up"],
            },
            "required_dimensions": ["trend", "momentum", "volume"],
            "weights": {"trend": 0.25, "momentum": 0.3, "volume": 0.25, "price_action": 0.2},
            "min_score": 0.65,
            "exit": {"mode": "any", "conditions": ["macd_bear", "ma20_falling"]},
        },
        "execution": {"cash": 100000, "stop_loss": 0.02, "stop_loss_pct": 0.02, "take_profit": 0.05, "max_hold_bars": 6, "paper_quantity": 500, "intraday_only": True},
    },
    {
        "strategy_id": "bond_stock_link",
        "name": "正股联动跟随",
        "description": "只在正股走强且转债同步上涨或相对强势时参与，排除正股反弹而转债滞涨的弱联动标的。",
        "config": {
            "dimensions": {
                "stock_linkage": {"mode": "any", "conditions": ["stock_bond_aligned_up", "bond_outperforming_stock_while_stock_rising"]},
                "trend": ["ma20_above"],
                "momentum": ["macd_bull"],
                "volume": {"mode": "any", "conditions": ["volume_surge", "volume_dry"]},
            },
            "required_dimensions": ["stock_linkage", "trend", "momentum"],
            "weights": {"stock_linkage": 0.4, "trend": 0.25, "momentum": 0.25, "volume": 0.1},
            "min_score": 0.6,
            "exit": {"mode": "any", "conditions": ["macd_bear", "ma20_falling"]},
        },
        "execution": {"cash": 100000, "stop_loss": 0.02, "stop_loss_pct": 0.02, "take_profit": 0.05, "max_hold_bars": 10, "paper_quantity": 500, "intraday_only": True},
    },
    {
        "strategy_id": "bond_ma_pullback",
        "name": "均线回踩再启动",
        "description": "趋势保持向上时等待回踩MA20/VWAP附近企稳，再次转强后参与，避免追逐远离均线的急拉。",
        "config": {
            "dimensions": {
                "trend": {"mode": "all", "conditions": ["ma20_above", "ma20_rising", "ma20_support"]},
                "vwap": {"mode": "any", "conditions": ["vwap_pullback", "vwap_reclaim"]},
                "momentum": {"mode": "any", "conditions": ["macd_turn_up", "kdj_turn_up"]},
            },
            "required_dimensions": ["trend", "momentum"],
            "weights": {"trend": 0.4, "vwap": 0.35, "momentum": 0.25},
            "min_score": 0.6,
            "exit": {"mode": "any", "conditions": ["macd_bear", "ma20_falling"]},
        },
        "execution": {"cash": 100000, "stop_loss": 0.02, "stop_loss_pct": 0.02, "take_profit": 0.05, "max_hold_bars": 10, "paper_quantity": 500, "intraday_only": True},
    },
]


def ensure_research_presets() -> dict:
    """幂等创建模板的首个不可变版本；绝不自动批准或开启模拟账户。"""
    from . import strategy_fusion

    created = []
    for preset in PRESETS:
        strategy_fusion.validate_fusion_config(preset["config"])
        current = store.get_fusion_strategy(preset["strategy_id"])
        if current:
            continue
        store.save_fusion_strategy(
            preset["strategy_id"], preset["name"], preset["description"],
            preset["config"], preset["execution"],
        )
        created.append(preset["strategy_id"])
    return {
        "created": created,
        "strategies": [
            {**store.get_fusion_strategy(p["strategy_id"]), "preset": True}
            for p in PRESETS
        ],
        "approval_required": True,
        "note": "模板可直接用于历史回归；只有完成样本外验证、人工审批后才可进入正式自动模拟账户。",
    }
