"""Application orchestration for Strategy Lab expanding-window validation.

The Application layer owns fold-by-fold parameter selection and reporting. Pure
window construction/scoring primitives live in Domain; historical market simulation
is supplied through an Infrastructure gateway until the backtest engine is migrated.
"""
from __future__ import annotations

from dataclasses import replace

from typing import Any

import numpy as np

from domain.strategy_lab.optimization import (
    build_walk_forward_folds,
    format_return_pct,
    iter_parameter_grid,
    neighboring_parameters,
    parameter_key,
    score_training_result,
    split_market_data,
)


class StrategyLabOptimizationService:
    def __init__(self, *, registry: Any, evaluate_parameters: Any,
                 cost: Any, event_scanner: Any = None, logger: Any = None) -> None:
        self._registry = registry
        self._evaluate = evaluate_parameters
        self._cost = cost
        self._event_scanner = event_scanner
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


    def optimize(self, key: str, dfs: dict, *, cash: float = 100_000.0,
                 split: float = 0.7, ctx_map: dict | None = None,
                 max_evals: int = 80) -> dict:
        """Run parameter search and all five anti-overfit guards in Application."""
        strategies = self._registry.STRATEGIES
        if key not in strategies:
            raise ValueError(f"未知策略：{key}")
        spec = strategies[key]
        if not spec.optimizable:
            raise ValueError(f"策略 {spec.name} 只做验证，不支持自动优化")
        if spec.kind != "trade":
            if self._event_scanner is None:
                raise RuntimeError("event-only strategy scanner is not configured")
            return self._event_scanner(spec, dfs, ctx_map or {}, max_evals)
        max_hold_param = spec.params.get("max_hold_bars")
        max_hold = max(
            (int(value) for value in max_hold_param.values), default=1,
        ) if max_hold_param is not None else 1
        cuts = split_market_data(dfs, split, embargo_bars=max_hold, logger=self._logger)
        if len(cuts) < 1:
            raise ValueError("有效标的不足：需要至少 1 只、且每只 >=40 根K线")
        combos = iter_parameter_grid(spec, max_evals)
        scores: dict[tuple, dict] = {}
        best = None
        for index, params in enumerate(combos):
            stats_ = self._evaluate(spec, dfs, cuts, params, ctx_map or {}, cash, self._cost)
            score = score_training_result(stats_["train"], spec.min_trades)
            scores[parameter_key(params)] = {
                "params": params, "score": score, "stats": stats_,
            }
            if best is None or score > best["score"]:
                best = {"params": params, "score": score, "stats": stats_}
            if self._logger and (index + 1) % 10 == 0:
                self._logger.debug(
                    "策略优化 %s 进度 %d/%d，当前最优分 %.3f",
                    key, index + 1, len(combos), best["score"],
                )
        if best is None or best["score"] <= -9.0:
            if self._logger:
                self._logger.warning(
                    "策略优化 %s：所有参数组合都未达到最小样本量 %d 笔",
                    key, spec.min_trades,
                )
            return {
                "strategy": key, "name": spec.name,
                "params_default": spec.defaults(),
                "error": (
                    f"所有参数组合在训练段的成交笔数都少于 {spec.min_trades} 笔，"
                    "无法给出可靠推荐（请换更长历史或更多标的）"
                ),
                "evaluated": len(combos),
            }

        # Random search may omit neighboring values; evaluate them before the stability guard.
        for neighbor in neighboring_parameters(spec, best["params"]):
            neighbor_key = parameter_key(neighbor)
            if neighbor_key in scores:
                continue
            neighbor_stats = self._evaluate(
                spec, dfs, cuts, neighbor, ctx_map or {}, cash, self._cost,
            )
            scores[neighbor_key] = {
                "params": neighbor,
                "score": score_training_result(neighbor_stats["train"], spec.min_trades),
                "stats": neighbor_stats,
            }
        train = best["stats"]["train"]
        test = best["stats"]["test"]
        guards = [
            {
                "name": "样本量",
                "ok": train["n"] >= spec.min_trades and test["n"] >= 2,
                "detail": (
                    f"训练 {train['n']} 笔 / 样本外 {test['n']} 笔"
                    f"（要求 ≥{spec.min_trades} / ≥2）"
                ),
            },
            {
                "name": "样本外收益",
                "ok": (test["mean_ret"] or 0) > 0,
                "detail": (
                    f"样本外单笔均值 {format_return_pct(test['mean_ret'])}"
                    "（要求 >0，否则是过拟合）"
                ),
            },
        ]
        neighbor_scores = []
        for neighbor in neighboring_parameters(spec, best["params"]):
            hit = scores.get(parameter_key(neighbor))
            if hit:
                neighbor_scores.append(hit["score"])
        if len(neighbor_scores) >= 2:
            neighbor_median = float(np.median(neighbor_scores))
            stable = neighbor_median > 0
            stability_detail = (
                f"相邻参数得分中位 {neighbor_median:.2f}"
                "（要求 >0，避免孤立尖峰）"
            )
        else:
            stable = True
            stability_detail = "可比较的相邻参数不足 2 个，跳过稳定性检查"
        guards.append({
            "name": "参数稳定性", "ok": stable, "detail": stability_detail,
        })

        stress_cost = replace(
            self._cost,
            slippage=self._cost.slippage * 2,
            commission=self._cost.commission * 2,
        )
        stress = self._evaluate(
            spec, dfs, cuts, best["params"], ctx_map or {}, cash, stress_cost,
        )
        stress_ok = (stress["test"]["mean_ret"] or 0) > 0
        guards.append({
            "name": "费用敏感性", "ok": stress_ok,
            "detail": (
                "滑点/佣金翻倍后样本外单笔均值 "
                f"{format_return_pct(stress['test']['mean_ret'])}（要求 >0）"
            ),
        })
        test_t = float(test.get("t_stat") or 0.0)
        guards.append({
            "name": "统计显著性", "ok": test_t >= 2.0,
            "detail": (
                f"样本外单笔 t={test_t:.2f}（要求 ≥2，即约 p<0.05；"
                "不足时只能算初步线索，不能当结论）"
            ),
        })
        passed = all(guard["ok"] for guard in guards)
        failed = [guard["name"] for guard in guards if not guard["ok"]]
        verdict = (
            "全部护栏通过：参数可进入人工复核（系统不会自动启用）"
            if passed else "不建议采用：未通过 " + "、".join(failed)
        )
        if self._logger:
            default_score = scores.get(parameter_key(dict(spec.defaults())), {}).get(
                "score", -9.9,
            )
            self._logger.info(
                "策略优化完成 %s：默认分 %.2f → 推荐分 %.2f，护栏%s",
                key, default_score, best["score"],
                "全部通过" if passed else "未通过(" + ",".join(failed) + ")",
            )
        return {
            "strategy": key, "name": spec.name, "kind": "trade",
            "split": split, "evaluated": len(combos),
            "current_params": spec.defaults(),
            "recommended_params": best["params"],
            "train": train, "test": test,
            "stress_test": {
                "mean_ret": stress["test"]["mean_ret"],
                "total_return": stress["test"]["total_return"],
            },
            "guards": guards, "verdict": verdict, "passed": passed,
        }


__all__ = ["StrategyLabOptimizationService"]
