"""Pure parameter-search and walk-forward algorithms for Strategy Lab.

These functions depend only on strategy metadata and tabular inputs; market access,
backtest execution, persistence, and API orchestration remain outside.
"""
from __future__ import annotations

import itertools
import math
from typing import Any

import numpy as np
import pandas as pd


def iter_parameter_grid(spec: Any, max_evals: int = 80) -> list[dict]:
    """生成参数组合列表：网格不超过 max_evals 时全量枚举，否则固定种子随机采样。

    参数:
        spec: 策略定义（params 里给出候选值）。
        max_evals: 最大评估次数（控制 API 延迟）。
    返回:
        参数组合列表（第一个是默认参数，保证「当前参数」一定被评估）。
    """
    keys = list(spec.params)
    all_values = [list(spec.params[k].values) for k in keys]
    total = math.prod(len(v) for v in all_values)
    default = dict(spec.defaults())
    if total <= max_evals:
        enumerated = [
            dict(zip(keys, combo, strict=True))
            for combo in itertools.product(*all_values)
        ]
        combos = [default] + [combo for combo in enumerated if combo != default]
        combos = combos[:max_evals]
    else:
        rng = np.random.default_rng(42)          # 固定种子：同样输入得到同样推荐，便于复现
        seen = {tuple(default[k] for k in keys)}
        combos = [default]
        while len(combos) < max_evals:
            combo = {k: spec.params[k].values[int(rng.integers(0, len(spec.params[k].values)))]
                     for k in keys}
            sig = tuple(combo[k] for k in keys)
            if sig in seen:
                continue
            seen.add(sig)
            combos.append(combo)
    return combos

def split_market_data(dfs: dict, split: float, embargo_bars: int = 1, logger: Any = None) -> dict:
    """按全市场共同时间边界切分，并在训练/测试间留 embargo，避免各券不同步切分。"""
    valid = {code: df for code, df in dfs.items() if len(df) >= 40}
    for code, df in dfs.items():
        if len(df) < 40 and logger:
            logger.warning("策略优化跳过 %s：数据仅 %d 根（<40），无法切分样本内外", code, len(df))
    if not valid:
        return {}
    all_times = []
    for df in valid.values():
        col = "datetime" if "datetime" in df.columns else "date"
        all_times.extend(pd.to_datetime(df[col]).dropna().tolist())
    timeline = pd.Index(sorted(set(all_times)))
    if len(timeline) < 20:
        return {}
    boundary_idx = max(1, min(int(len(timeline) * split), len(timeline) - 1))
    boundary = timeline[boundary_idx]
    embargo = max(1, int(embargo_bars))
    cuts = {}
    for code, df in valid.items():
        col = "datetime" if "datetime" in df.columns else "date"
        times = pd.to_datetime(df[col])
        if not times.is_monotonic_increasing:
            if logger:
                logger.warning("策略优化跳过 %s：时间序列未按升序排列", code)
            continue
        test_start = int(times.searchsorted(boundary, side="left"))
        train_end = max(0, test_start - embargo)
        if train_end < 20 or len(df) - test_start < 10:
            if logger:
                logger.warning("策略优化跳过 %s：共同切分边界后样本不足", code)
            continue
        cuts[code] = {"train_end": train_end, "test_start": test_start}
    return cuts

def build_walk_forward_folds(dfs: dict, n_splits: int = 4,
                        initial_train_ratio: float = 0.5,
                        embargo_bars: int = 1) -> list[dict]:
    """按全市场共同时间轴构建 expanding-window 滚动样本外窗口。"""
    if not 2 <= int(n_splits) <= 10:
        raise ValueError("Walk-forward 窗口数需在2~10之间")
    if not 0.4 <= float(initial_train_ratio) <= 0.8:
        raise ValueError("初始训练占比需在0.4~0.8之间")
    valid = {code: df for code, df in dfs.items() if len(df) >= 60}
    if not valid:
        return []
    all_times = []
    for df in valid.values():
        col = "datetime" if "datetime" in df.columns else "date"
        all_times.extend(pd.to_datetime(df[col]).dropna().tolist())
    timeline = pd.Index(sorted(set(all_times)))
    if len(timeline) < 80:
        return []
    first_test = max(40, int(len(timeline) * initial_train_ratio))
    remaining = len(timeline) - first_test
    test_size = remaining // int(n_splits)
    if test_size < 10:
        return []
    embargo = max(1, int(embargo_bars))
    folds = []
    for fold_idx in range(int(n_splits)):
        start_idx = first_test + fold_idx * test_size
        end_idx = len(timeline) if fold_idx == int(n_splits) - 1 else start_idx + test_size
        start_time = timeline[start_idx]
        end_time = timeline[end_idx] if end_idx < len(timeline) else None
        cuts = {}
        for code, df in valid.items():
            col = "datetime" if "datetime" in df.columns else "date"
            times = pd.to_datetime(df[col])
            if not times.is_monotonic_increasing:
                continue
            test_start = int(times.searchsorted(start_time, side="left"))
            test_end = (len(df) if end_time is None else
                        int(times.searchsorted(end_time, side="left")))
            train_end = max(0, test_start - embargo)
            if train_end < 40 or test_end - test_start < 10:
                continue
            cuts[code] = {"train_end": train_end, "test_start": test_start,
                          "test_end": test_end}
        if cuts:
            folds.append({
                "fold": fold_idx + 1, "test_start": str(start_time),
                "test_end": str(timeline[end_idx - 1]),
                "cuts": cuts,
            })
    return folds

def score_training_result(stats_: dict, min_trades: int) -> float:
    """参数择优目标：单笔收益 t 统计量（同时惩罚「笔数太少」的偶然高收益）。

    参数:
        stats_: _trade_stats 的结果（训练段）。
        min_trades: 最小成交笔数（低于此值直接判负分，不参与择优）。
    返回:
        目标分（越大越好）；样本不足返回 -9.9。
    """
    if stats_["n"] < min_trades:
        return -9.9
    return float(stats_["t_stat"] or 0.0)

def parameter_key(params: dict) -> tuple:
    """把参数字典转成可哈希的元组键（用于邻居查找）。"""
    return tuple(sorted(params.items()))

def neighboring_parameters(spec: Any, params: dict) -> list[dict]:
    """返回参数空间中与当前组合「仅一个参数相邻」的邻居（参数稳定性检查用）。"""
    out = []
    for k, v in params.items():
        vals = list(spec.params[k].values)
        if v not in vals:
            continue
        idx = vals.index(v)
        for j in (idx - 1, idx + 1):
            if 0 <= j < len(vals):
                nb = dict(params)
                nb[k] = vals[j]
                out.append(nb)
    return out

def format_return_pct(v) -> str:
    """把小数收益格式化为百分比文本（None 显示为“-”）。"""
    return "-" if v is None else f"{float(v) * 100:.3f}%"

__all__ = ["iter_parameter_grid", "split_market_data", "build_walk_forward_folds", "score_training_result", "parameter_key", "neighboring_parameters", "format_return_pct"]
