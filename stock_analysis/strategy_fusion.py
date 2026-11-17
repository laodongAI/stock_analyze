# -*- coding: utf-8 -*-
"""可配置多维规律融合信号编译器。

本模块只把已收盘bar上的因果特征编译为入场/退出条件，不负责成交或收益计算。
真实成交必须交给统一 backtest.run_backtest 执行，避免研究统计和交易回测口径分裂。
"""
from __future__ import annotations

from typing import Any

import pandas as pd

from .behavior_research import extract_intraday_features


# 特征名 -> 研究维度。指标是状态描述，不单独代表买卖建议。
FEATURE_DIMENSIONS = {
    "trend": {"ma20_above", "ma20_rising", "ma20_falling", "ma20_support"},
    "momentum": {"macd_bull", "macd_bear", "macd_turn_up", "kdj_oversold", "kdj_turn_up"},
    "volume": {"volume_surge", "volume_dry"},
    "volatility": {"range_expand"},
    "price_action": {"ret3_up", "ret3_down"},
}

def _feature_masks(bars: pd.DataFrame) -> dict[str, pd.Series]:
    range_base = bars["range_pct"].shift(1).rolling(20, min_periods=8).median()
    masks = {
        "ret3_down": bars["ret_3"] <= -0.005,
        "ret3_up": bars["ret_3"] >= 0.005,
        "volume_surge": bars["volume_ratio"] >= 1.5,
        "volume_dry": bars["volume_ratio"] <= 0.7,
        "ma20_support": (bars["low"] <= bars["ma20"] * 1.003) & (bars["close"] >= bars["ma20"]),
        "ma20_above": bars["close"] > bars["ma20"],
        "ma20_rising": bars["ma20_slope"] > 0,
        "ma20_falling": bars["ma20_slope"] < 0,
        "macd_bull": bars["macd_dif"] > bars["macd_dea"],
        "macd_turn_up": bars["macd_turn_up"],
        "macd_bear": bars["macd_dif"] < bars["macd_dea"],
        "kdj_oversold": bars["kdj_j"] < 20,
        "kdj_turn_up": bars["kdj_turn_up"],
        "range_expand": bars["range_pct"] > range_base * 1.5,
    }
    return {key: value.fillna(False).astype(bool) for key, value in masks.items()}


def _compile_group(spec: Any, masks: dict[str, pd.Series], label: str) -> pd.Series:
    if isinstance(spec, list):
        conditions, mode = spec, "all"
    elif isinstance(spec, dict):
        conditions = spec.get("conditions", [])
        mode = str(spec.get("mode", "all")).lower()
    else:
        raise ValueError(f"{label} 必须是条件数组或对象")
    if mode not in ("all", "any"):
        raise ValueError(f"{label}.mode 仅支持 all/any")
    if not isinstance(conditions, list) or not conditions:
        raise ValueError(f"{label}.conditions 不能为空")
    unknown = [name for name in conditions if name not in masks]
    if unknown:
        raise ValueError(f"{label} 包含未知特征：{','.join(map(str, unknown))}")
    selected = [masks[name] for name in conditions]
    result = selected[0].copy()
    for item in selected[1:]:
        result = (result & item) if mode == "all" else (result | item)
    return result.fillna(False)


def build_fusion_signals(bars: pd.DataFrame, config: dict) -> dict:
    """按维度组合条件；维度间默认 AND，维度内支持 all/any，可选加权评分。

    config 示例：
    {
      "dimensions": {
        "trend": {"mode":"all","conditions":["ma20_above","ma20_rising"]},
        "momentum": {"mode":"any","conditions":["macd_turn_up","kdj_turn_up"]},
        "volume": ["volume_surge"]
      },
      "required_dimensions": ["trend","momentum"],
      "weights": {"trend":0.4,"momentum":0.35,"volume":0.25},
      "min_score": 0.65,
      "exit": {"mode":"any","conditions":["macd_bear","ma20_falling"]}
    }
    """
    if not isinstance(config, dict):
        raise ValueError("融合策略配置必须是对象")
    dimensions = config.get("dimensions")
    if not isinstance(dimensions, dict) or not dimensions:
        raise ValueError("至少配置一个规律维度")
    bars, summary = extract_intraday_features(bars)
    if not summary.get("available"):
        raise ValueError(summary.get("reason", "分钟行情数据不足"))
    masks = _feature_masks(bars)

    groups = {}
    for dimension, spec in dimensions.items():
        if dimension not in FEATURE_DIMENSIONS:
            raise ValueError(f"未知规律维度：{dimension}")
        conditions = spec if isinstance(spec, list) else spec.get("conditions", []) if isinstance(spec, dict) else []
        invalid = [name for name in conditions if name not in FEATURE_DIMENSIONS[dimension]]
        if invalid:
            raise ValueError(f"{dimension} 维度不支持特征：{','.join(map(str, invalid))}")
        groups[dimension] = _compile_group(spec, masks, dimension)

    required = config.get("required_dimensions", list(groups))
    if not isinstance(required, list) or not required:
        raise ValueError("required_dimensions 不能为空")
    unknown_required = [name for name in required if name not in groups]
    if unknown_required:
        raise ValueError(f"必选维度未配置：{','.join(map(str, unknown_required))}")

    weights = config.get("weights") or {}
    if not isinstance(weights, dict):
        raise ValueError("weights 必须是对象")
    normalized_weights = {}
    for dimension in groups:
        value = float(weights.get(dimension, 1.0))
        if value < 0 or value != value or value == float("inf"):
            raise ValueError(f"{dimension} 权重必须是有限非负数")
        normalized_weights[dimension] = value
    total_weight = sum(normalized_weights.values())
    if total_weight <= 0:
        raise ValueError("权重总和必须大于0")

    score = pd.Series(0.0, index=bars.index)
    for dimension, mask in groups.items():
        score = score + mask.astype(float) * normalized_weights[dimension]
    score = score / total_weight
    min_score = float(config.get("min_score", 1.0))
    if not 0 <= min_score <= 1:
        raise ValueError("min_score 必须在0~1之间")

    required_pass = pd.Series(True, index=bars.index)
    for dimension in required:
        required_pass &= groups[dimension]
    entry = required_pass & (score >= min_score)

    exit_spec = config.get("exit")
    exit_signal = (_compile_group(exit_spec, masks, "exit")
                   if exit_spec else pd.Series(False, index=bars.index))
    return {
        "bars": bars,
        "entry": entry.fillna(False),
        "exit_sig": exit_signal.fillna(False),
        "score": score,
        "dimension_pass": groups,
        "feature_masks": masks,
        "summary": summary,
        "config": config,
        "execution_note": "信号在当前bar收盘后确认；成交价格必须由统一回测引擎按下一可执行时点模拟。",
    }
