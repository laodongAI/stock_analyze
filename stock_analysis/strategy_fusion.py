# -*- coding: utf-8 -*-
"""可配置多维规律融合信号编译器。

本模块只把已收盘bar上的因果特征编译为入场/退出条件，不负责成交或收益计算。
真实成交必须交给统一 backtest.run_backtest 执行，避免研究统计和交易回测口径分裂。
"""
from __future__ import annotations

from typing import Any

import pandas as pd

from .behavior_research import extract_intraday_features
from .backtest import run_backtest
from .config import BOND_COST, BOND_MINUTE_PARAMS
from dataclasses import replace


# 特征名 -> 研究维度。指标是状态描述，不单独代表买卖建议。
FEATURE_DIMENSIONS = {
    "trend": {"ma20_above", "ma20_rising", "ma20_falling", "ma20_support"},
    "momentum": {"macd_bull", "macd_bear", "macd_turn_up", "kdj_oversold", "kdj_turn_up"},
    "volume": {"volume_surge", "volume_dry"},
    "volatility": {"range_expand"},
    "price_action": {"ret3_up", "ret3_down"},
    "stock_linkage": {
        "stock_rising", "stock_falling", "bond_outperforming_stock",
        "bond_underperforming_stock", "stock_bond_aligned_up",
        "bond_outperforming_stock_while_stock_rising", "stock_bond_divergence",
    },
}

def _feature_masks(bars: pd.DataFrame, stock_bars: pd.DataFrame | None = None) -> tuple[dict[str, pd.Series], bool, float]:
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
    # 正股联动严格按相同时间戳对齐；缺少正股分钟数据时全部 fail-closed。
    stock_prepared, stock_summary = extract_intraday_features(stock_bars)
    stock_features = pd.DataFrame({
        "datetime": pd.Series(dtype="datetime64[ns]"),
        "stock_ret_3": pd.Series(dtype="float64"),
    })
    if stock_summary.get("available"):
        stock_features = stock_prepared[["datetime", "ret_3"]].rename(
            columns={"ret_3": "stock_ret_3"}
        )
    aligned = bars[["datetime", "ret_3"]].merge(
        stock_features, on="datetime", how="left"
    )
    stock_ret = (
        pd.to_numeric(aligned["stock_ret_3"], errors="coerce")
        if "stock_ret_3" in aligned else pd.Series(float("nan"), index=aligned.index)
    )
    bond_ret = pd.to_numeric(aligned["ret_3"], errors="coerce")
    relative = bond_ret - stock_ret
    linkage = {
        "stock_rising": stock_ret > 0.002,
        "stock_falling": stock_ret < -0.002,
        "bond_outperforming_stock": relative > 0.003,
        "bond_outperforming_stock_while_stock_rising": (relative > 0.003) & (stock_ret > 0.002),
        "bond_underperforming_stock": relative < -0.01,
        "stock_bond_aligned_up": (stock_ret > 0.002) & (bond_ret > 0.002),
        "stock_bond_divergence": (stock_ret > 0.002) & (bond_ret < -0.002),
    }
    for key, value in linkage.items():
        masks[key] = pd.Series(value.to_numpy(), index=bars.index).fillna(False).astype(bool)
    return (
        {key: value.fillna(False).astype(bool) for key, value in masks.items()},
        bool(stock_summary.get("available")),
        float(stock_ret.notna().mean()) if len(stock_ret) else 0.0,
    )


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
    if any(not isinstance(name, str) for name in conditions):
        raise ValueError(f"{label}.conditions 必须全部使用字符串特征名")
    unknown = [name for name in conditions if name not in masks]
    if unknown:
        raise ValueError(f"{label} 包含未知特征：{','.join(map(str, unknown))}")
    selected = [masks[name] for name in conditions]
    result = selected[0].copy()
    for item in selected[1:]:
        result = (result & item) if mode == "all" else (result | item)
    return result.fillna(False)


def validate_fusion_config(config: dict) -> dict:
    """只校验策略定义结构，不依赖行情数据，供保存策略前使用。"""
    validate_fusion_config(config)
    dimensions = config.get("dimensions")
    if not isinstance(dimensions, dict) or not dimensions:
        raise ValueError("至少配置一个规律维度")
    masks = {name: pd.Series([False]) for names in FEATURE_DIMENSIONS.values() for name in names}
    for dimension, spec in dimensions.items():
        if dimension not in FEATURE_DIMENSIONS:
            raise ValueError(f"未知规律维度：{dimension}")
        conditions = spec if isinstance(spec, list) else spec.get("conditions", []) if isinstance(spec, dict) else []
        if any(not isinstance(name, str) for name in conditions):
            raise ValueError(f"{dimension}.conditions 必须全部使用字符串特征名")
        invalid = [name for name in conditions if name not in FEATURE_DIMENSIONS[dimension]]
        if invalid:
            raise ValueError(f"{dimension} 维度不支持特征：{','.join(invalid)}")
        _compile_group(spec, masks, dimension)
    required = config.get("required_dimensions", list(dimensions))
    if not isinstance(required, list) or not required:
        raise ValueError("required_dimensions 不能为空")
    unknown = [name for name in required if name not in dimensions]
    if unknown:
        raise ValueError(f"必选维度未配置：{','.join(map(str, unknown))}")
    weights = config.get("weights") or {}
    if not isinstance(weights, dict):
        raise ValueError("weights 必须是对象")
    unknown_weights = [name for name in weights if name not in dimensions]
    if unknown_weights:
        raise ValueError(f"权重引用了未配置维度：{','.join(map(str, unknown_weights))}")
    total = 0.0
    for dimension in dimensions:
        try:
            value = float(weights.get(dimension, 1.0))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{dimension} 权重必须是有限非负数") from exc
        if not pd.notna(value) or value < 0 or value == float("inf"):
            raise ValueError(f"{dimension} 权重必须是有限非负数")
        total += value
    if total <= 0:
        raise ValueError("权重总和必须大于0")
    try:
        score = float(config.get("min_score", 1.0))
    except (TypeError, ValueError) as exc:
        raise ValueError("min_score 必须是0~1之间的数字") from exc
    if not pd.notna(score) or not 0 <= score <= 1:
        raise ValueError("min_score 必须在0~1之间")
    if config.get("exit"):
        _compile_group(config["exit"], masks, "exit")
    return config


def build_fusion_signals(bars: pd.DataFrame, config: dict,
                         stock_bars: pd.DataFrame | None = None) -> dict:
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
    masks, stock_linkage_available, stock_linkage_match_ratio = _feature_masks(bars, stock_bars)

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
    unknown_weights = [name for name in weights if name not in groups]
    if unknown_weights:
        raise ValueError(f"权重引用了未配置维度：{','.join(map(str, unknown_weights))}")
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
    try:
        min_score = float(config.get("min_score", 1.0))
    except (TypeError, ValueError) as exc:
        raise ValueError("min_score 必须是0~1之间的数字") from exc
    if not 0 <= min_score <= 1 or not pd.notna(min_score):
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
        "stock_linkage_available": stock_linkage_available,
        "stock_linkage_match_ratio": stock_linkage_match_ratio,
        "summary": summary,
        "config": config,
        "execution_note": "信号在当前bar收盘后确认；成交价格必须由统一回测引擎按下一可执行时点模拟。",
    }



def run_fusion_backtest(bars: pd.DataFrame, code: str, config: dict,
                        cash: float = 100_000.0, stop_loss: float | None = None,
                        take_profit: float | None = None, max_hold_bars: int = 12,
                        intraday_only: bool = True,
                        stock_bars: pd.DataFrame | None = None) -> dict:
    """将融合信号交给统一事件驱动引擎回测，禁止用信号bar收盘价成交。"""
    import math

    if not math.isfinite(float(cash)) or not 1000 <= float(cash) <= 100_000_000:
        raise ValueError("回测资金需在1000~1亿元之间")
    if not 0 <= int(max_hold_bars) <= 240:
        raise ValueError("最长持有bar数需在0~240之间")
    base = BOND_MINUTE_PARAMS
    sl = base.stop_loss if stop_loss is None else float(stop_loss)
    tp = base.take_profit if take_profit is None else float(take_profit)
    if not math.isfinite(sl) or not 0 < sl <= 0.5:
        raise ValueError("止损比例需在0~50%之间")
    if not math.isfinite(tp) or not 0 <= tp <= 1:
        raise ValueError("止盈比例需在0~100%之间")

    signals = build_fusion_signals(bars, config, stock_bars=stock_bars)
    work = signals["bars"].copy()
    work["date"] = pd.to_datetime(work["datetime"]).dt.normalize()
    work["entry"] = signals["entry"].reset_index(drop=True)
    params = replace(base, stop_loss=sl, take_profit=tp)
    result = run_backtest(
        work, str(code), params, cost=BOND_COST, initial_cash=float(cash),
        bars_per_year=48 * 242, exit_sig=signals["exit_sig"],
        max_hold_bars=int(max_hold_bars), intraday_only=bool(intraday_only),
    )
    trades = result.trades.copy()
    for column in ("entry_time", "exit_time"):
        if column in trades:
            trades[column] = trades[column].astype(str)
    equity = result.equity
    step = max(1, len(equity) // 800)
    return {
        "strategy": "pattern_fusion",
        "code": str(code),
        "config": config,
        "execution": {
            "cash": float(cash), "stop_loss": sl, "take_profit": tp,
            "max_hold_bars": int(max_hold_bars), "intraday_only": bool(intraday_only),
            "cost_model": "BOND_COST",
            "fill_rule": "signal_after_bar_close_next_executable_open",
        },
        "metrics": result.metrics,
        "signal_count": int(signals["entry"].sum()),
        "stock_linkage_available": signals["stock_linkage_available"],
        "stock_linkage_match_ratio": signals["stock_linkage_match_ratio"],
        "bars": int(len(work)),
        "data_range": [str(work["datetime"].iloc[0]), str(work["datetime"].iloc[-1])],
        "trades": trades.round(6).to_dict("records"),
        "equity": {
            "times": equity.index[::step].astype(str).tolist(),
            "values": equity.iloc[::step].round(2).tolist(),
        },
        "dimension_hits": {
            name: int(mask.sum()) for name, mask in signals["dimension_pass"].items()
        },
        "note": "该结果为历史回测，不是实时信号；使用统一可转债成本模型和下一可执行bar开盘成交规则。",
    }
