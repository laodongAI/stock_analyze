"""Application orchestration for Strategy Lab expanding-window validation.

The Application layer owns fold-by-fold parameter selection and reporting. Pure
window construction/scoring primitives live in Domain; historical market simulation
is supplied through an Infrastructure gateway until the backtest engine is migrated.
"""
from __future__ import annotations

from typing import Any

import numpy as np

from domain.strategy_lab.optimization import (
    build_walk_forward_folds,
    iter_parameter_grid,
    score_training_result,
)


class StrategyLabOptimizationService:
    def __init__(self, *, registry: Any, evaluate_parameters: Any,
                 cost: Any, logger: Any = None) -> None:
        self._registry = registry
        self._evaluate = evaluate_parameters
        self._cost = cost
        self._logger = logger

    def walk_forward(self, key: str, dfs: dict, *, cash: float = 100_000.0,
                     ctx_map: dict | None = None, max_evals: int = 60,
                     n_splits: int = 4, initial_train_ratio: float = 0.5) -> dict:
        """Select parameters on each expanding training window and score its OOS window."""
        strategies = self._registry.STRATEGIES
        if key not in strategies:
            raise ValueError(f"未知策略：{key}")
        spec = strategies[key]
        if not spec.optimizable or spec.kind != "trade":
            raise ValueError(f"策略 {spec.name} 不支持交易类 Walk-forward")
        if cash < 1000:
            raise ValueError("资金需 >= 1000")
        max_hold_param = spec.params.get("max_hold_bars")
        max_hold = max(
            (int(value) for value in max_hold_param.values), default=1,
        ) if max_hold_param is not None else 1
        folds = build_walk_forward_folds(
            dfs, n_splits=n_splits, initial_train_ratio=initial_train_ratio,
            embargo_bars=max_hold,
        )
        if len(folds) < 2:
            raise ValueError("有效历史不足：至少需要80个共同时间点，并能形成2个以上测试窗口")
        combos = iter_parameter_grid(spec, max(10, min(int(max_evals), 120)))
        results = []
        for fold in folds:
            best = None
            for params in combos:
                stats_ = self._evaluate(
                    spec, dfs, fold["cuts"], params, ctx_map or {}, cash, self._cost,
                )
                score = score_training_result(stats_["train"], spec.min_trades)
                if best is None or score > best["score"]:
                    best = {"params": params, "score": score, "stats": stats_}
            if best is None or best["score"] <= -9.0:
                results.append({
                    "fold": fold["fold"], "test_start": fold["test_start"],
                    "test_end": fold["test_end"], "status": "训练样本不足",
                    "evaluated": len(combos), "train": None, "test": None,
                    "selected_params": None,
                })
                continue
            train, test = best["stats"]["train"], best["stats"]["test"]
            results.append({
                "fold": fold["fold"], "test_start": fold["test_start"],
                "test_end": fold["test_end"],
                "status": "有样本" if test["n"] else "测试窗无交易",
                "evaluated": len(combos), "train": train, "test": test,
                "selected_params": best["params"],
                "train_score": round(float(best["score"]), 4),
            })
        valid_tests = [r["test"] for r in results if r.get("test") and r["test"]["n"]]
        trade_count = sum(int(item["n"]) for item in valid_tests)
        weighted_mean = (
            sum(float(item["mean_ret"] or 0) * int(item["n"]) for item in valid_tests)
            / trade_count
        ) if trade_count else None
        fold_returns = [float(item["total_return"]) for item in valid_tests]
        positive_folds = sum(value > 0 for value in fold_returns)
        enough = len(valid_tests) >= 3 and trade_count >= max(10, spec.min_trades)
        verdict = (
            "多个滚动样本外窗口均有交易；结果仍需更长历史、成本压力和独立组合账户复核"
            if enough else
            "滚动样本外证据不足：有效窗口或交易样本不足，不得据此认定策略有效"
        )
        return {
            "strategy": key, "name": spec.name, "method": "expanding_window",
            "initial_train_ratio": float(initial_train_ratio),
            "n_splits": int(n_splits), "embargo_bars": max_hold,
            "evaluated_per_fold": len(combos), "folds": results,
            "oos_summary": {
                "valid_folds": len(valid_tests), "total_folds": len(results),
                "trades": trade_count,
                "weighted_mean_trade_return": (
                    None if weighted_mean is None else round(weighted_mean, 5)
                ),
                "positive_folds": positive_folds,
                "positive_fold_ratio": (
                    round(positive_folds / len(valid_tests), 4) if valid_tests else None
                ),
                "mean_fold_security_return": (
                    round(float(np.mean(fold_returns)), 5) if fold_returns else None
                ),
            },
            "return_basis": "逐标的等额资金研究代理；不是共享现金组合账户收益",
            "verdict": verdict, "passed": False,
        }


__all__ = ["StrategyLabOptimizationService"]
