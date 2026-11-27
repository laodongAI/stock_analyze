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
from .portfolio import run_portfolio
from .config import BOND_COST, BOND_MINUTE_PARAMS
from dataclasses import replace


# 特征名 -> 研究维度。指标是状态描述，不单独代表买卖建议。
FEATURE_DIMENSIONS = {
    "trend": {"ma20_above", "ma20_rising", "ma20_falling", "ma20_support"},
    "momentum": {"macd_bull", "macd_bear", "macd_turn_up", "kdj_oversold", "kdj_turn_up"},
    "volume": {"volume_surge", "volume_dry"},
    "volatility": {"range_expand"},
    "vwap": {"vwap_above", "vwap_reclaim", "vwap_pullback", "vwap_slope_up"},
    "price_action": {"ret3_up", "ret3_down"},
    "stock_linkage": {
        "stock_rising", "stock_falling", "bond_outperforming_stock",
        "bond_underperforming_stock", "stock_bond_aligned_up",
        "bond_outperforming_stock_while_stock_rising", "stock_bond_divergence",
    },
}

def _feature_masks(bars: pd.DataFrame, stock_bars: pd.DataFrame | None = None) -> tuple[dict[str, pd.Series], bool, float, pd.Series]:
    range_base = bars["range_pct"].shift(1).rolling(20, min_periods=8).median()
    # 日内 VWAP 必须按交易日重置，不能把前一交易日成交量带入当天；
    # 只使用当前及已完成 bar，作为可选规律维度，不改变现有默认策略。
    time_col = "datetime" if "datetime" in bars.columns else "date"
    session = pd.to_datetime(bars[time_col], errors="coerce").dt.normalize()
    volume = pd.to_numeric(bars["volume"], errors="coerce").fillna(0.0).clip(lower=0.0)
    typical = (
        pd.to_numeric(bars["high"], errors="coerce")
        + pd.to_numeric(bars["low"], errors="coerce")
        + pd.to_numeric(bars["close"], errors="coerce")
    ) / 3.0
    cumulative_value = (typical * volume).groupby(session).cumsum()
    cumulative_volume = volume.groupby(session).cumsum()
    vwap = cumulative_value / cumulative_volume.where(cumulative_volume > 0)
    close = pd.to_numeric(bars["close"], errors="coerce")
    open_price = pd.to_numeric(bars["open"], errors="coerce")
    low = pd.to_numeric(bars["low"], errors="coerce")
    prev_close = close.groupby(session).shift(1)
    prev_vwap = vwap.groupby(session).shift(1)
    touch = low <= vwap * 1.003
    recent_touch = touch.groupby(session).transform(
        lambda values: values.shift(1).rolling(5, min_periods=1).max()
    ).fillna(0).astype(bool)
    volume_ratio = pd.to_numeric(bars["volume_ratio"], errors="coerce").fillna(0.0)
    ma20 = pd.to_numeric(bars["ma20"], errors="coerce")
    ma20_slope = pd.to_numeric(bars["ma20_slope"], errors="coerce")
    above_vwap = close > (vwap + 1e-8)  # 消除浮点误差，避免价格恰好等于 VWAP 时误报
    vwap_masks = {
        "vwap_above": above_vwap,
        "vwap_reclaim": above_vwap & (prev_close <= prev_vwap) & (touch | recent_touch),
        "vwap_pullback": (
            (touch | recent_touch) & above_vwap & (close > open_price)
            & (close >= ma20) & (ma20_slope > 0) & (volume_ratio >= 0.8)
        ),
        "vwap_slope_up": vwap > vwap.groupby(session).shift(3),
    }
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
    masks.update(vwap_masks)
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
    stock_data_mask = stock_ret.notna().reset_index(drop=True)
    return (
        {key: value.fillna(False).astype(bool) for key, value in masks.items()},
        bool(stock_summary.get("available")),
        float(stock_data_mask.mean()) if len(stock_data_mask) else 0.0,
        stock_data_mask,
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
    if not isinstance(config, dict):
        raise ValueError("融合策略配置必须是对象")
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
        conflicts = [
            {"ma20_rising", "ma20_falling"},
            {"macd_bull", "macd_bear"},
            {"ret3_up", "ret3_down"},
            {"volume_surge", "volume_dry"},
            {"stock_rising", "stock_falling"},
            {"stock_bond_aligned_up", "stock_bond_divergence"},
        ]
        selected_set = set(conditions)
        for pair in conflicts:
            if pair.issubset(selected_set):
                raise ValueError(f"{dimension} 维度包含互斥条件：{' / '.join(sorted(pair))}")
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
    score_scope = str(config.get("score_scope", "all_dimensions")).lower()
    if score_scope not in ("all_dimensions", "optional_dimensions"):
        raise ValueError("score_scope 仅支持 all_dimensions/optional_dimensions")
    if score_scope == "optional_dimensions":
        scoring_dimensions = [name for name in dimensions if name not in required]
        if scoring_dimensions and sum(float(weights.get(name, 1.0)) for name in scoring_dimensions) <= 0:
            raise ValueError("参与评分的可选维度权重总和必须大于0")
    try:
        score = float(config.get("min_score", 1.0))
    except (TypeError, ValueError) as exc:
        raise ValueError("min_score 必须是0~1之间的数字") from exc
    if not pd.notna(score) or not 0 <= score <= 1:
        raise ValueError("min_score 必须在0~1之间")
    score_scope = str(config.get("score_scope", "all_dimensions")).lower()
    if score_scope not in ("all_dimensions", "optional_dimensions"):
        raise ValueError("score_scope 仅支持 all_dimensions/optional_dimensions")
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
    validate_fusion_config(config)
    dimensions = config.get("dimensions")
    bars, summary = extract_intraday_features(bars)
    if not summary.get("available"):
        raise ValueError(summary.get("reason", "分钟行情数据不足"))
    masks, stock_linkage_available, stock_linkage_match_ratio, stock_data_mask = _feature_masks(bars, stock_bars)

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

    score_scope = str(config.get("score_scope", "all_dimensions")).lower()
    score_dimensions = (
        [name for name in groups if name not in required]
        if score_scope == "optional_dimensions" else list(groups)
    )
    if score_scope not in ("all_dimensions", "optional_dimensions"):
        raise ValueError("score_scope 仅支持 all_dimensions/optional_dimensions")
    # 必选维度只承担硬门槛；optional_dimensions 模式下，评分只衡量可选维度，
    # 避免必选维度权重总和过高导致评分门槛失去筛选作用。
    if not score_dimensions:
        score = pd.Series(1.0, index=bars.index)
        score_weights = {}
    else:
        raw_score_weights = {
            name: normalized_weights[name] for name in score_dimensions
        }
        score_total = sum(raw_score_weights.values())
        if score_total <= 0:
            raise ValueError("参与评分的维度权重总和必须大于0")
        score_weights = {
            name: value / score_total for name, value in raw_score_weights.items()
        }
        score = pd.Series(0.0, index=bars.index)
        for dimension in score_dimensions:
            score = score + groups[dimension].astype(float) * score_weights[dimension]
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
        "stock_linkage_data_coverage": stock_linkage_match_ratio,
        "stock_linkage_missing_bars": int((~stock_data_mask).sum()),
        "stock_linkage_condition_hits": {
            name: int(groups[name].sum()) for name in groups if name == "stock_linkage"
        },
        "score_scope": score_scope,
        "score_dimensions": score_dimensions,
        "score_weights": score_weights,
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
        "stock_linkage_data_coverage": signals["stock_linkage_data_coverage"],
        "stock_linkage_missing_bars": signals["stock_linkage_missing_bars"],
        "score_scope": signals["score_scope"],
        "score_dimensions": signals["score_dimensions"],
        "score_weights": signals["score_weights"],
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

def run_fusion_portfolio_walk_forward(
    dfs: dict[str, pd.DataFrame],
    stock_dfs: dict[str, pd.DataFrame | None],
    codes: list[str],
    config: dict,
    cash: float = 100_000.0,
    stop_loss: float = 0.02,
    take_profit: float = 0.03,
    max_hold_bars: int = 12,
    intraday_only: bool = True,
    n_splits: int = 4,
    initial_history_ratio: float = 0.5,
    max_positions: int = 5,
    max_position_pct: float = 0.2,
    max_total_exposure: float = 0.95,
) -> dict:
    """固定融合配置的滚动样本外组合验证；不在测试窗口重新拟合参数。"""
    import math

    validate_fusion_config(config)
    if not math.isfinite(float(cash)) or not 1000 <= float(cash) <= 100_000_000:
        raise ValueError("组合资金需在1000~1亿元之间")
    if not 2 <= int(n_splits) <= 8:
        raise ValueError("滚动窗口数需在2~8之间")
    if not 0.3 <= float(initial_history_ratio) <= 0.8:
        raise ValueError("初始历史占比需在0.3~0.8之间")
    if not 1 <= int(max_hold_bars) <= 240:
        raise ValueError("最长持有bar数需在1~240之间")
    if not 0 < float(stop_loss) <= 0.5 or not 0 <= float(take_profit) <= 1:
        raise ValueError("止损或止盈参数超出范围")
    if not dfs:
        raise ValueError("没有可验证的转债行情")

    compiled = {}
    timeline = set()
    linkage = {}
    for code in codes:
        source = dfs.get(code)
        if source is None or len(source) < 60:
            continue
        signals = build_fusion_signals(source, config, stock_bars=stock_dfs.get(code))
        bars = signals["bars"].reset_index(drop=True)
        compiled[code] = signals
        timeline.update(pd.to_datetime(bars["datetime"]).tolist())
        linkage[code] = {
            "available": signals["stock_linkage_available"],
            "match_ratio": signals["stock_linkage_match_ratio"],
            "data_coverage": signals["stock_linkage_data_coverage"],
            "missing_bars": signals["stock_linkage_missing_bars"],
        }
    timeline = sorted(timeline)
    first_test = int(len(timeline) * float(initial_history_ratio))
    remaining = len(timeline) - first_test
    if len(compiled) < 2:
        raise ValueError("至少需要2只具有60根以上5分钟行情的转债")
    if remaining < int(n_splits) * 2:
        raise ValueError("样本外时间长度不足以划分指定滚动窗口")

    params = replace(BOND_MINUTE_PARAMS, stop_loss=float(stop_loss),
                     take_profit=float(take_profit))
    folds = []
    for fold_no in range(int(n_splits)):
        start_pos = first_test + (remaining * fold_no) // int(n_splits)
        end_pos = first_test + (remaining * (fold_no + 1)) // int(n_splits)
        test_times = timeline[start_pos:end_pos]
        if not test_times:
            continue
        test_start, test_end = test_times[0], test_times[-1]
        fold_dfs, overrides = {}, {}
        for code, signals in compiled.items():
            bars = signals["bars"].reset_index(drop=True)
            bars["date"] = pd.to_datetime(bars["datetime"]).dt.normalize()
            stamps = pd.to_datetime(bars["datetime"])
            test_idx = [int(i) for i in bars.index[(stamps >= test_start) & (stamps <= test_end)]]
            if not test_idx:
                continue
            first_idx = test_idx[0]
            warmup = []
            prior = bars.index[stamps < test_start]
            if len(prior):
                prior_idx = int(prior[-1])
                warmup.append(prior_idx)
                prior_day = pd.to_datetime(bars.iloc[prior_idx]["date"])
                earlier_day = bars.index[pd.to_datetime(bars["date"]) < prior_day]
                if len(earlier_day):
                    warmup.append(int(earlier_day[-1]))
            indices = sorted(set(warmup + test_idx))
            warmup_set = set(warmup)
            fold_bars = bars.iloc[indices].reset_index(drop=True)
            fold_bars["date"] = pd.to_datetime(fold_bars["datetime"]).dt.normalize()
            fold_dfs[code] = fold_bars
            entry = signals["entry"].iloc[indices].astype(bool).tolist()
            exits = signals["exit_sig"].iloc[indices].astype(bool).tolist()
            for j, source_idx in enumerate(indices):
                if source_idx in warmup_set:
                    entry[j] = False
                    exits[j] = False
            overrides[code] = {"entry": entry, "exit": exits}
        if len(fold_dfs) < 2:
            folds.append({
                "fold": fold_no + 1, "test_start": str(test_start),
                "test_end": str(test_end), "status": "skipped",
                "reason": "该窗口内有效行情不足2只转债",
            })
            continue
        result = run_portfolio(
            fold_dfs, params, "off", float(cash), None, None, 48 * 242,
            max_positions=max_positions, max_position_pct=max_position_pct,
            max_total_exposure=max_total_exposure, signal_overrides=overrides,
            max_hold_bars=int(max_hold_bars), intraday_only=bool(intraday_only),
        )
        metrics = result["metrics"]
        folds.append({
            "fold": fold_no + 1, "test_start": str(test_start),
            "test_end": str(test_end), "status": "completed",
            "codes": list(fold_dfs), "metrics": metrics,
            "trades": len(result["trades"]),
            "rejected_entries": result["account"]["rejected_entries"],
            "max_exposure": result["account"]["max_exposure_seen"],
            "significance": result["significance"],
        })

    completed = [item for item in folds if item["status"] == "completed"]
    returns = [float(item["metrics"]["total_return"]) for item in completed]
    drawdowns = [float(item["metrics"]["max_drawdown"]) for item in completed]
    trade_count = sum(int(item["trades"]) for item in completed)
    positive = sum(value > 0 for value in returns)
    return {
        "strategy": "pattern_fusion_walk_forward",
        "config": config,
        "execution": {
            "cash_per_fold": float(cash), "stop_loss": float(stop_loss),
            "take_profit": float(take_profit), "max_hold_bars": int(max_hold_bars),
            "intraday_only": bool(intraday_only), "cost_model": "BOND_COST",
            "fill_rule": "signal_after_bar_close_next_executable_open",
            "account_model": "shared_cash_per_fold",
        },
        "validation": {
            "method": "fixed_config_rolling_out_of_sample",
            "initial_history_ratio": float(initial_history_ratio),
            "total_folds": int(n_splits), "completed_folds": len(completed),
            "positive_folds": positive,
            "positive_fold_ratio": round(positive / len(completed), 4) if completed else None,
            "mean_fold_return": round(float(pd.Series(returns).mean()), 4) if returns else None,
            "median_fold_return": round(float(pd.Series(returns).median()), 4) if returns else None,
            "worst_fold_return": round(min(returns), 4) if returns else None,
            "mean_fold_max_drawdown": round(float(pd.Series(drawdowns).mean()), 4) if drawdowns else None,
            "worst_fold_max_drawdown": round(min(drawdowns), 4) if drawdowns else None,
            "total_trades": trade_count,
            "return_basis": "每个样本外窗口以相同初始资金独立回测；窗口收益不拼接复利；策略配置在全部窗口冻结，不在测试窗口调参。",
        },
        "stock_linkage": linkage,
        "folds": folds,
    }

def build_fusion_ablation_variants(config: dict, max_variants: int = 32) -> list[dict]:
    """生成确定性的维度消融/组合配置；不改变维度内部条件、退出条件和执行规则。"""
    from itertools import combinations

    validate_fusion_config(config)
    dimensions = list(config["dimensions"])
    if len(dimensions) > 6:
        raise ValueError("当前最多支持6个融合维度的消融分析")
    if not 1 <= int(max_variants) <= 64:
        raise ValueError("max_variants需在1~64之间")
    variants = [{"key": "baseline", "label": "完整策略", "dimensions": dimensions,
                 "config": dict(config)}]
    seen = {tuple(dimensions)}
    # 先保证关键的逐维删除实验，再补齐其它维度组合。
    preferred = ["stock_linkage", "momentum", "volume"]
    for dimension in preferred + dimensions:
        if dimension not in dimensions:
            continue
        selected = [name for name in dimensions if name != dimension]
        if not selected or tuple(selected) in seen:
            continue
        required = [name for name in config.get("required_dimensions", dimensions)
                    if name in selected]
        if not required:
            continue
        variant_config = dict(config)
        variant_config["dimensions"] = {name: config["dimensions"][name] for name in selected}
        variant_config["required_dimensions"] = required
        variant_config["weights"] = {
            name: value for name, value in (config.get("weights") or {}).items()
            if name in selected
        }
        validate_fusion_config(variant_config)
        variants.append({
            "key": f"without_{dimension}", "label": f"去掉{dimension}",
            "dimensions": selected, "removed_dimensions": [dimension],
            "config": variant_config,
        })
        seen.add(tuple(selected))
        if len(variants) >= int(max_variants):
            return variants
    # 列出其余组合，便于判断规律之间的互补/冗余；最多保留 max_variants。
    for size in range(1, len(dimensions)):
        for selected_tuple in combinations(dimensions, size):
            selected = list(selected_tuple)
            if selected_tuple in seen:
                continue
            required = [name for name in config.get("required_dimensions", dimensions)
                        if name in selected]
            if not required:
                continue
            variant_config = dict(config)
            variant_config["dimensions"] = {name: config["dimensions"][name] for name in selected}
            variant_config["required_dimensions"] = required
            variant_config["weights"] = {
                name: value for name, value in (config.get("weights") or {}).items()
                if name in selected
            }
            validate_fusion_config(variant_config)
            variants.append({
                "key": "combo_" + "_".join(selected),
                "label": " + ".join(selected),
                "dimensions": selected, "config": variant_config,
            })
            seen.add(selected_tuple)
            if len(variants) >= int(max_variants):
                return variants
    return variants[:int(max_variants)]


def run_fusion_ablation(
    dfs: dict[str, pd.DataFrame], stock_dfs: dict[str, pd.DataFrame | None],
    codes: list[str], config: dict, cash: float = 100_000.0,
    stop_loss: float = 0.02, take_profit: float = 0.03,
    max_hold_bars: int = 12, intraday_only: bool = True,
    max_positions: int = 5, max_position_pct: float = 0.2,
    max_total_exposure: float = 0.95, max_variants: int = 32,
) -> dict:
    """同一行情、资金和执行口径下比较完整策略、逐维删除及维度组合。"""
    variants = build_fusion_ablation_variants(config, max_variants=max_variants)
    if len(dfs) < 2:
        raise ValueError("消融实验至少需要2只有效转债")
    prepared_dfs, ranges = {}, {}
    for code in codes:
        source = dfs.get(code)
        if source is None or len(source) < 60:
            continue
        prepared = source.copy().reset_index(drop=True)
        prepared["date"] = pd.to_datetime(prepared["datetime"]).dt.normalize()
        prepared_dfs[code] = prepared
        ranges[code] = [str(prepared["datetime"].iloc[0]), str(prepared["datetime"].iloc[-1])]
    if len(prepared_dfs) < 2:
        raise ValueError("有效转债不足2只，消融实验至少需要2只")
    params = replace(BOND_MINUTE_PARAMS, stop_loss=float(stop_loss),
                     take_profit=float(take_profit))
    results = []
    baseline_return = baseline_drawdown = None
    for variant in variants:
        overrides, dimension_hits = {}, {name: 0 for name in variant["dimensions"]}
        for code, bars in prepared_dfs.items():
            signals = build_fusion_signals(
                dfs[code], variant["config"], stock_bars=stock_dfs.get(code))
            overrides[code] = {
                "entry": signals["entry"].reset_index(drop=True).tolist(),
                "exit": signals["exit_sig"].reset_index(drop=True).tolist(),
            }
            for name, mask in signals["dimension_pass"].items():
                dimension_hits[name] += int(mask.sum())
        result = run_portfolio(
            prepared_dfs, params, "off", float(cash), None, None, 48 * 242,
            max_positions=max_positions, max_position_pct=max_position_pct,
            max_total_exposure=max_total_exposure, signal_overrides=overrides,
            max_hold_bars=int(max_hold_bars), intraday_only=bool(intraday_only),
        )
        metrics = result["metrics"]
        if variant["key"] == "baseline":
            baseline_return = float(metrics["total_return"])
            baseline_drawdown = float(metrics["max_drawdown"])
        results.append({
            "key": variant["key"], "label": variant["label"],
            "dimensions": variant["dimensions"],
            "removed_dimensions": variant.get("removed_dimensions", []),
            "metrics": metrics, "trades": len(result["trades"]),
            "positive_trades": sum(float(t.get("pnl", 0)) > 0 for t in result["trades"]),
            "positive_bond_ratio": round(
                sum(float(item.get("total_return") or 0) > 0 for item in result["per_bond"])
                / len(result["per_bond"]), 4) if result["per_bond"] else None,
            "mean_bond_return": round(float(pd.Series([
                item.get("total_return") for item in result["per_bond"]
                if item.get("total_return") is not None
            ]).mean()), 6) if result["per_bond"] else None,
            "worst_bond_return": min(
                (float(item["total_return"]) for item in result["per_bond"]
                 if item.get("total_return") is not None), default=None),
            "per_bond": result["per_bond"],
            "rejected_entries": result["account"]["rejected_entries"],
            "max_exposure": result["account"]["max_exposure_seen"],
            "dimension_hits": dimension_hits,
            "benchmark_buy_hold": result["significance"]["benchmark_buy_hold"],
        })
    for item in results:
        item["return_delta_vs_baseline"] = (
            round(float(item["metrics"]["total_return"]) - baseline_return, 6)
            if baseline_return is not None else None)
        item["drawdown_delta_vs_baseline"] = (
            round(float(item["metrics"]["max_drawdown"]) - baseline_drawdown, 6)
            if baseline_drawdown is not None else None)
    return {
        "method": "controlled_dimension_ablation",
        "strategy_config": config, "codes": list(prepared_dfs),
        "data_ranges": ranges, "cash": float(cash),
        "execution": {
            "stop_loss": float(stop_loss), "take_profit": float(take_profit),
            "max_hold_bars": int(max_hold_bars), "intraday_only": bool(intraday_only),
            "max_positions": int(max_positions), "max_position_pct": float(max_position_pct),
            "max_total_exposure": float(max_total_exposure),
            "cost_model": "BOND_COST",
            "fill_rule": "signal_after_bar_close_next_executable_open",
        },
        "variants": results,
        "note": "所有变体使用完全相同的行情、区间、共享资金、仓位限制、成本和成交规则；仅调整规律维度。删除必选维度后保留其余原必选维度，权重按剩余维度重新归一化。回测是全区间对照，需结合样本外窗口复验。",
    }


def classify_market_regimes(index_bars: pd.DataFrame) -> pd.DataFrame:
    """用已完成的指数日线识别牛/震荡/熊/高风险状态。"""
    if index_bars is None or index_bars.empty or not {"date", "close"}.issubset(index_bars.columns):
        raise ValueError("大盘日线缺少date/close数据")
    frame = index_bars[["date", "close"]].copy()
    frame["date"] = pd.to_datetime(frame["date"]).dt.normalize()
    frame["close"] = pd.to_numeric(frame["close"], errors="coerce")
    frame = frame.dropna().sort_values("date").drop_duplicates("date").reset_index(drop=True)
    if len(frame) < 30:
        raise ValueError("大盘日线至少需要30个交易日才能识别市场状态")
    frame["ma20"] = frame["close"].rolling(20, min_periods=20).mean()
    frame["ma20_prev5"] = frame["ma20"].shift(5)
    frame["return_1d"] = frame["close"].pct_change()
    frame["vol20"] = frame["return_1d"].rolling(20, min_periods=15).std()
    frame["vol60"] = frame["return_1d"].rolling(60, min_periods=30).std()
    frame["drawdown20"] = frame["close"] / frame["close"].rolling(20, min_periods=20).max() - 1
    state = pd.Series("unknown", index=frame.index, dtype="object")
    valid_trend = frame["ma20"].notna() & frame["ma20_prev5"].notna()
    state.loc[valid_trend] = "sideways"
    bull = (frame["close"] > frame["ma20"]) & (frame["ma20"] > frame["ma20_prev5"])
    bear = (frame["close"] < frame["ma20"]) & (frame["ma20"] < frame["ma20_prev5"])
    high_risk = (
        (frame["vol20"] > frame["vol60"] * 1.35)
        | (frame["drawdown20"] <= -0.06)
        | (frame["return_1d"] <= -0.025)
    )
    state.loc[bull.fillna(False)] = "bull"
    state.loc[bear.fillna(False)] = "bear"
    state.loc[high_risk.fillna(False)] = "high_risk"
    frame["regime"] = state
    frame["risk_level"] = state.map(
        {"bull": "normal", "sideways": "normal", "bear": "elevated", "high_risk": "high"}
    )
    return frame


def align_market_regimes_to_bars(
    bars: pd.DataFrame, regime_daily: pd.DataFrame
) -> pd.Series:
    """将指数状态映射到转债分钟bar；严格使用前一已完成交易日的指数状态。"""
    if bars is None or bars.empty or "datetime" not in bars:
        raise ValueError("转债分钟行情缺少datetime")
    left = pd.DataFrame({
        "_position": range(len(bars)),
        "bar_date": pd.to_datetime(bars["datetime"]).dt.normalize(),
    }).sort_values("bar_date")
    right = regime_daily[["date", "regime"]].copy()
    right["date"] = pd.to_datetime(right["date"]).dt.normalize()
    right = right.sort_values("date")
    aligned = pd.merge_asof(
        left, right, left_on="bar_date", right_on="date",
        direction="backward", allow_exact_matches=False,
    ).sort_values("_position")
    return aligned["regime"].fillna("unknown").reset_index(drop=True)


def run_fusion_market_regime_analysis(
    dfs: dict[str, pd.DataFrame], stock_dfs: dict[str, pd.DataFrame | None],
    codes: list[str], config: dict, index_bars: pd.DataFrame,
    cash: float = 100_000.0, stop_loss: float = 0.02,
    take_profit: float = 0.03, max_hold_bars: int = 12,
    intraday_only: bool = True, max_positions: int = 5,
    max_position_pct: float = 0.2, max_total_exposure: float = 0.95,
) -> dict:
    """按前一交易日已知的大盘状态筛选入场，分别回测各状态下的策略表现。"""
    validate_fusion_config(config)
    regimes = classify_market_regimes(index_bars)
    prepared_dfs, base_signals, aligned_states, counts, ranges = {}, {}, {}, {}, {}
    for code in codes:
        source = dfs.get(code)
        if source is None or len(source) < 60:
            continue
        signals = build_fusion_signals(source, config, stock_bars=stock_dfs.get(code))
        bars = signals["bars"].reset_index(drop=True)
        bars["date"] = pd.to_datetime(bars["datetime"]).dt.normalize()
        prepared_dfs[code] = bars
        base_signals[code] = signals
        aligned_states[code] = align_market_regimes_to_bars(bars, regimes)
        ranges[code] = [str(bars["datetime"].iloc[0]), str(bars["datetime"].iloc[-1])]
    if len(prepared_dfs) < 2:
        raise ValueError("市场状态分析至少需要2只有效转债")
    params = replace(BOND_MINUTE_PARAMS, stop_loss=float(stop_loss),
                     take_profit=float(take_profit))
    state_names = ["bull", "sideways", "bear", "high_risk"]
    for state in state_names + ["unknown"]:
        counts[state] = sum(int((series == state).sum()) for series in aligned_states.values())
    scenarios = []
    for state in state_names:
        overrides = {}
        for code, signals in base_signals.items():
            state_mask = aligned_states[code].eq(state)
            overrides[code] = {
                "entry": (signals["entry"].reset_index(drop=True) & state_mask).tolist(),
                "exit": signals["exit_sig"].reset_index(drop=True).tolist(),
            }
        result = run_portfolio(
            prepared_dfs, params, "off", float(cash), None, None, 48 * 242,
            max_positions=max_positions, max_position_pct=max_position_pct,
            max_total_exposure=max_total_exposure, signal_overrides=overrides,
            max_hold_bars=int(max_hold_bars), intraday_only=bool(intraday_only),
        )
        scenarios.append({
            "regime": state, "bars": counts[state],
            "metrics": result["metrics"], "trades": len(result["trades"]),
            "positive_trades": sum(float(t.get("pnl", 0)) > 0 for t in result["trades"]),
            "rejected_entries": result["account"]["rejected_entries"],
            "max_exposure": result["account"]["max_exposure_seen"],
            "benchmark_buy_hold": result["significance"]["benchmark_buy_hold"],
            "interpretation": {
                "bull": "观察趋势延续策略是否获得更高收益与较低回撤",
                "sideways": "观察震荡环境是否需要降低追涨类信号权重",
                "bear": "观察弱势环境下策略是否应降低仓位或暂停入场",
                "high_risk": "观察高波动/快速下跌期间是否应限制新开仓",
            }[state],
        })
    return {
        "method": "previous_completed_index_day_regime_filter",
        "index_bars": int(len(regimes)),
        "index_range": [str(regimes["date"].iloc[0].date()), str(regimes["date"].iloc[-1].date())],
        "regime_thresholds": {
            "trend": "收盘价相对MA20及MA20五日斜率",
            "high_risk": "20日波动率高于60日波动率1.35倍，或20日回撤<=-6%，或单日跌幅<=-2.5%",
            "mapping": "分钟bar只使用前一已完成交易日指数状态，不使用当日尚未收盘的指数日线",
        },
        "codes": list(prepared_dfs), "data_ranges": ranges,
        "regime_bar_counts": counts, "scenarios": scenarios,
        "note": "每个状态场景只允许该状态下的新入场，退出条件保持原策略；仓位可跨状态延续，按入场状态归因。各场景独立共享资金回测，收益不拼接。",
    }

def run_fusion_regime_combination_matrix(
    dfs: dict[str, pd.DataFrame], stock_dfs: dict[str, pd.DataFrame | None],
    codes: list[str], config: dict, index_bars: pd.DataFrame,
    cash: float = 100_000.0, max_variants: int = 6,
    n_splits: int = 3, initial_history_ratio: float = 0.5,
    max_positions: int = 5, max_position_pct: float = 0.2,
    max_total_exposure: float = 0.95,
) -> dict:
    """市场状态×规律组合×风险配置×成本的滚动样本外实验矩阵。"""
    import math
    validate_fusion_config(config)
    if not math.isfinite(float(cash)) or not 1000 <= float(cash) <= 100_000_000:
        raise ValueError("组合资金需在1000~1亿元之间")
    if not 2 <= int(n_splits) <= 5:
        raise ValueError("矩阵滚动窗口数需在2~5之间")
    if not 0.3 <= float(initial_history_ratio) <= 0.8:
        raise ValueError("初始历史占比需在0.3~0.8之间")
    variants = build_fusion_ablation_variants(config, max_variants=max_variants)
    regimes = classify_market_regimes(index_bars)
    compiled, state_by_code, all_times = {}, {}, set()
    for code in codes:
        source = dfs.get(code)
        if source is None or len(source) < 60:
            continue
        signals = build_fusion_signals(source, config, stock_bars=stock_dfs.get(code))
        bars = signals["bars"].reset_index(drop=True)
        bars["date"] = pd.to_datetime(bars["datetime"]).dt.normalize()
        compiled[code] = {"bars": bars, "signals": signals}
        state_by_code[code] = align_market_regimes_to_bars(bars, regimes)
        all_times.update(pd.to_datetime(bars["datetime"]).tolist())
    timeline = sorted(all_times)
    if len(compiled) < 2:
        raise ValueError("矩阵实验至少需要2只有效转债")
    first_test = int(len(timeline) * float(initial_history_ratio))
    test_times = timeline[first_test:]
    if len(test_times) < int(n_splits) * 2:
        raise ValueError("样本外时间长度不足以划分矩阵滚动窗口")
    remaining = len(test_times)
    # 三档风险画像对所有市场状态交叉测试，避免把某个仓位方案预先绑定某种状态。
    profiles = {
        "conservative": {"name": "保守", "position_scale": 0.25, "stop_loss": 0.012, "take_profit": 0.018, "max_hold_bars": 6},
        "balanced": {"name": "均衡", "position_scale": 0.50, "stop_loss": 0.018, "take_profit": 0.025, "max_hold_bars": 10},
        "aggressive": {"name": "积极", "position_scale": 0.75, "stop_loss": 0.025, "take_profit": 0.035, "max_hold_bars": 14},
    }
    states = ["bull", "sideways", "bear", "high_risk"]
    costs = (1.0, 1.5, 2.0)
    cells = []
    fold_summaries = []
    variant_signal_cache = {}
    for variant in variants:
        variant_signal_cache[variant["key"]] = {}
        for code in compiled:
            variant_signal_cache[variant["key"]][code] = build_fusion_signals(
                dfs[code], variant["config"], stock_bars=stock_dfs.get(code))
    for fold_no in range(int(n_splits)):
        lo = first_test + (remaining * fold_no) // int(n_splits)
        hi = first_test + (remaining * (fold_no + 1)) // int(n_splits)
        fold_times = timeline[lo:hi]
        if not fold_times:
            continue
        start, end = fold_times[0], fold_times[-1]
        fold_cells = []
        for variant in variants:
            for state in states:
                for profile_key, profile in profiles.items():
                    for cost_multiplier in costs:
                        fold_dfs, overrides = {}, {}
                        for code, item in compiled.items():
                            bars = item["bars"]
                            stamps = pd.to_datetime(bars["datetime"])
                            selected = bars.index[(stamps >= start) & (stamps <= end)].tolist()
                            if not selected:
                                continue
                            prior = bars.index[stamps < start].tolist()
                            warmup = prior[-2:]
                            indices = sorted(set(warmup + selected))
                            subset = bars.iloc[indices].reset_index(drop=True)
                            fold_dfs[code] = subset
                            entry, exits = [], []
                            variant_signals = variant_signal_cache[variant["key"]][code]
                            source_entry = variant_signals["entry"].reset_index(drop=True)
                            source_exit = variant_signals["exit_sig"].reset_index(drop=True)
                            regime_series = state_by_code[code]
                            for source_idx in indices:
                                is_warmup = source_idx in warmup
                                is_state = regime_series.iloc[source_idx] == state
                                entry.append(bool(source_entry.iloc[source_idx]) and is_state and not is_warmup)
                                exits.append(bool(source_exit.iloc[source_idx]) if not is_warmup else False)
                            overrides[code] = {"entry": entry, "exit": exits}
                        if len(fold_dfs) < 2:
                            continue
                        position_pct = max(0.01, min(1.0, float(max_position_pct) * profile["position_scale"]))
                        exposure = max(0.1, min(1.0, float(max_total_exposure) * profile["position_scale"]))
                        params = replace(BOND_MINUTE_PARAMS, stop_loss=profile["stop_loss"], take_profit=profile["take_profit"])
                        cost = replace(
                            BOND_COST, commission=BOND_COST.commission * cost_multiplier,
                            min_commission=BOND_COST.min_commission * cost_multiplier,
                            slippage=BOND_COST.slippage * cost_multiplier,
                        )
                        result = run_portfolio(
                            fold_dfs, params, "off", float(cash), None, None, 48 * 242,
                            max_positions=max_positions, max_position_pct=position_pct,
                            max_total_exposure=exposure, signal_overrides=overrides,
                            max_hold_bars=profile["max_hold_bars"],
                            intraday_only=True, cost=cost,
                        )
                        metrics = result["metrics"]
                        cell = {
                            "fold": fold_no + 1, "test_start": str(start), "test_end": str(end),
                            "variant": variant["key"], "variant_label": variant["label"],
                            "regime": state, "risk_profile": profile["name"],
                            "position_scale": profile["position_scale"],
                            "max_position_pct": position_pct, "max_total_exposure": exposure,
                            "stop_loss": profile["stop_loss"], "take_profit": profile["take_profit"],
                            "max_hold_bars": profile["max_hold_bars"],
                            "cost_multiplier": cost_multiplier, "metrics": metrics,
                            "trades": len(result["trades"]),
                            "rejected_entries": result["account"]["rejected_entries"],
                            "max_exposure": result["account"]["max_exposure_seen"],
                            "codes": list(fold_dfs),
                        }
                        cells.append(cell)
                        fold_cells.append(cell)
        fold_summaries.append({
            "fold": fold_no + 1, "test_start": str(start), "test_end": str(end),
            "cell_count": len(fold_cells),
        })
    # 汇总只按同一状态/组合/风险画像/成本档位跨样本外窗口聚合。
    grouped = {}
    for cell in cells:
        key = (cell["variant"], cell["regime"], cell["risk_profile"], cell["cost_multiplier"])
        grouped.setdefault(key, []).append(cell)
    summaries = []
    for (variant, regime, risk_profile, multiplier), items in grouped.items():
        returns = [float(x["metrics"]["total_return"]) for x in items]
        drawdowns = [float(x["metrics"]["max_drawdown"]) for x in items]
        summaries.append({
            "variant": variant, "regime": regime, "risk_profile": risk_profile,
            "cost_multiplier": multiplier, "completed_folds": len(items),
            "positive_folds": sum(x > 0 for x in returns),
            "positive_fold_ratio": round(sum(x > 0 for x in returns) / len(returns), 4),
            "mean_return": round(float(pd.Series(returns).mean()), 6),
            "median_return": round(float(pd.Series(returns).median()), 6),
            "worst_return": round(min(returns), 6),
            "mean_max_drawdown": round(float(pd.Series(drawdowns).mean()), 6),
            "worst_max_drawdown": round(min(drawdowns), 6),
            "total_trades": sum(int(x["trades"]) for x in items),
            "mean_max_exposure": round(float(pd.Series([x["max_exposure"] for x in items]).mean()), 4),
        })
    return {
        "method": "regime_dimension_risk_cost_rolling_oos_matrix",
        "strategy_config": config, "codes": list(compiled),
        "data_ranges": {
            code: [str(item["bars"]["datetime"].iloc[0]), str(item["bars"]["datetime"].iloc[-1])]
            for code, item in compiled.items()
        },
        "index_range": [str(regimes["date"].iloc[0].date()), str(regimes["date"].iloc[-1].date())],
        "validation": {
            "initial_history_ratio": float(initial_history_ratio),
            "n_splits": int(n_splits), "completed_folds": len(fold_summaries),
            "folds": fold_summaries,
            "config_frozen": True,
            "note": "初始历史段仅用于指标预热；所有矩阵单元均在后续滚动样本外窗口运行。每个窗口独立重置资金。风险画像在实验前固定，不能根据本轮测试收益挑选。",
        },
        "dimensions": [x["key"] for x in variants],
        "regimes": states, "risk_profiles": profiles,
        "cost_multipliers": list(costs),
        "cell_count": len(cells), "cells": cells, "summaries": summaries,
        "note": "每个单元只允许对应市场状态下的新入场，退出信号保持原规律组合；成本倍数仅改变佣金和滑点。收益仅代表该状态条件下的独立样本外实验，不是可直接拼接的收益曲线。",
    }

