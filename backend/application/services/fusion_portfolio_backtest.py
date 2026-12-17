"""Application use cases for immutable fusion-strategy portfolio experiments."""
from __future__ import annotations

from typing import Any, Callable, Mapping

import pandas as pd

from application.services.backtest_parameters import with_parameter_overrides


class FusionPortfolioBacktestError(ValueError):
    pass


class FusionPortfolioBacktestService:
    def __init__(
        self, *, catalog: Any, fetch_bond_bars: Callable,
        fetch_stock_bars: Callable, fetch_index_bars: Callable,
        bond_stock_mapping: Callable, build_signals: Callable,
        run_portfolio: Callable, run_ablation: Callable, run_market_regime: Callable,
        run_regime_matrix: Callable, run_walk_forward: Callable,
        fetch_spot: Callable, rank_candidates: Callable, presets: Any,
        minute_params: Any, bond_cost: Any, logger: Any,
    ):
        self.catalog = catalog
        self.fetch_bond_bars, self.fetch_stock_bars = fetch_bond_bars, fetch_stock_bars
        self.fetch_index_bars, self.bond_stock_mapping = fetch_index_bars, bond_stock_mapping
        self.build_signals, self.run_portfolio = build_signals, run_portfolio
        self.run_ablation, self.run_market_regime, self.run_regime_matrix = run_ablation, run_market_regime, run_regime_matrix
        self.run_walk_forward = run_walk_forward
        self.fetch_spot, self.rank_candidates, self.presets = fetch_spot, rank_candidates, presets
        self.minute_params, self.bond_cost, self.logger = minute_params, bond_cost, logger

    def _definition(self, body: Mapping[str, Any]) -> tuple[str, dict]:
        strategy_id = str(body.get("strategy_id", "")).strip()
        version = body.get("version")
        definition = self.catalog.get(strategy_id, int(version) if version is not None else None)
        if not definition:
            raise FusionPortfolioBacktestError("未找到指定融合策略版本")
        return strategy_id, definition

    def _codes(self, body: Mapping[str, Any], message: str) -> list[str]:
        raw = body.get("codes", [])
        if isinstance(raw, str):
            raw = raw.replace("，", ",").split(",")
        if not isinstance(raw, (list, tuple)):
            raise FusionPortfolioBacktestError("codes必须是代码数组或逗号分隔字符串")
        codes = list(dict.fromkeys(str(value).strip() for value in raw if str(value).strip()))
        if len(codes) > 10:
            raise FusionPortfolioBacktestError("最多选择10只可转债")
        invalid = [code for code in codes if len(code) != 6 or not code.isdigit()]
        if invalid:
            raise FusionPortfolioBacktestError("代码必须是6位数字：" + "、".join(invalid))
        if len(codes) < 2:
            raise FusionPortfolioBacktestError(message)
        return codes
    def _load_data(self, codes: list[str]) -> tuple[dict, dict, list]:
        frames, stock_frames, skipped = {}, {}, []
        for code in codes:
            try:
                frame = self.fetch_bond_bars(code, "5")
                if frame is None or len(frame) < 60:
                    skipped.append(f"{code}:5分钟数据不足60根")
                    continue
                frames[code] = frame
                stock_frame = None
                try:
                    stock_code = self.bond_stock_mapping(code).get("stock_code")
                    if stock_code:
                        stock_frame = self.fetch_stock_bars(stock_code, "5")
                except Exception:
                    self.logger.exception("融合实验读取正股行情失败 code=%s", code)
                stock_frames[code] = stock_frame
            except Exception as exc:
                self.logger.warning("融合实验读取转债行情失败 code=%s error=%s", code, exc)
                skipped.append(f"{code}:行情读取失败")
        return frames, stock_frames, skipped

    def _prepared_signals(self, definition: dict, frames: dict, stock_frames: dict):
        prepared, overrides, linkage, ranges = {}, {}, {}, {}
        for code, frame in frames.items():
            signals = self.build_signals(frame, definition["config"], stock_bars=stock_frames.get(code))
            bars = signals["bars"].reset_index(drop=True)
            bars["date"] = pd.to_datetime(bars["datetime"]).dt.normalize()
            prepared[code] = bars
            ranges[code] = [str(bars["datetime"].iloc[0]), str(bars["datetime"].iloc[-1])]
            overrides[code] = {
                "entry": signals["entry"].reset_index(drop=True).tolist(),
                "exit": signals["exit_sig"].reset_index(drop=True).tolist(),
            }
            linkage[code] = {
                "available": signals["stock_linkage_available"],
                "match_ratio": signals["stock_linkage_match_ratio"],
                "data_coverage": signals.get("stock_linkage_data_coverage"),
                "missing_bars": signals.get("stock_linkage_missing_bars"),
            }
        return prepared, overrides, linkage, ranges

    def portfolio(self, body: Mapping[str, Any]) -> dict:
        strategy_id, definition = self._definition(body)
        codes = self._codes(body, "融合组合回测至少选择2只可转债")
        execution = definition["execution"]
        cash = float(body.get("cash", execution["cash"]))
        max_positions = int(body.get("max_positions", 5))
        max_position_pct = float(body.get("max_position_pct", 0.2))
        max_total_exposure = float(body.get("max_total_exposure", 0.95))
        if not 1000 <= cash <= 100_000_000:
            raise FusionPortfolioBacktestError("组合资金需在1000~1亿元之间")
        if not 1 <= max_positions <= 20:
            raise FusionPortfolioBacktestError("最大持仓数需在1~20之间")
        if not 0.01 <= max_position_pct <= 1 or not 0.01 <= max_total_exposure <= 1:
            raise FusionPortfolioBacktestError("单券仓位或组合总仓位上限不合法")
        frames, stock_frames, skipped = self._load_data(codes)
        prepared, overrides, linkage, ranges = self._prepared_signals(definition, frames, stock_frames)
        if len(prepared) < 2:
            raise FusionPortfolioBacktestError(
                f"有效转债不足2只，无法执行组合回测（跳过：{';'.join(skipped)}）"
            )
        params = self._minute_params(float(execution["stop_loss"]), float(execution["take_profit"]))
        result = self.run_portfolio(
            prepared, params, "off", cash, None, None, 48 * 242,
            entry_mode="breakout", max_positions=max_positions,
            max_position_pct=max_position_pct, max_total_exposure=max_total_exposure,
            signal_overrides=overrides, max_hold_bars=int(execution["max_hold_bars"]),
            intraday_only=bool(execution.get("intraday_only", True)),
        )
        result.update({
            "strategy": definition["name"], "strategy_id": strategy_id,
            "strategy_version": definition["version"], "codes": list(prepared),
            "skipped": skipped, "data_ranges": ranges, "stock_linkage": linkage,
            "execution": execution,
            "note": "共享现金组合回测；同时刻信号按放量强度降序、代码升序分配资金；信号收盘确认后下一可执行bar开盘成交。",
        })
        return result

    def ablation(self, body: Mapping[str, Any]) -> dict:
        strategy_id, definition = self._definition(body)
        codes = self._codes(body, "消融实验至少选择2只可转债")
        execution = definition["execution"]
        frames, stock_frames, skipped = self._load_data(codes)
        if len(frames) < 2:
            raise FusionPortfolioBacktestError(f"有效转债不足2只（跳过：{';'.join(skipped)}）")
        result = self.run_ablation(
            frames, stock_frames, list(frames), definition["config"],
            cash=float(body.get("cash", execution["cash"])),
            stop_loss=float(execution["stop_loss"]),
            take_profit=float(execution["take_profit"]),
            max_hold_bars=int(execution["max_hold_bars"]),
            intraday_only=bool(execution.get("intraday_only", True)),
            max_positions=int(body.get("max_positions", 5)),
            max_position_pct=float(body.get("max_position_pct", 0.2)),
            max_total_exposure=float(body.get("max_total_exposure", 0.95)),
            max_variants=int(body.get("max_variants", 32)),
        )
        result.update({
            "strategy_id": strategy_id, "strategy_version": definition["version"],
            "strategy_name": definition["name"], "skipped": skipped,
        })
        return result

    def research_compare(self, body: Mapping[str, Any]) -> dict:
        selector_weights = {
            "bond_oversold_v1": {"rebound": 0.25, "kdj_15m": 0.25, "volume": 0.10, "premium": 0.15, "macd_acceleration_15m": 0.15, "stock_linkage_15m": 0.10},
            "bond_trend_accel": {"macd_acceleration_15m": 0.30, "macd_5m": 0.25, "bond_momentum": 0.15, "volume": 0.15, "liquidity": 0.10, "stock_linkage_15m": 0.05},
            "bond_open_strength": {"stock_strength": 0.25, "bond_momentum": 0.20, "volume": 0.20, "liquidity": 0.15, "macd_5m": 0.10, "macd_acceleration_15m": 0.10},
            "bond_stock_link": {"stock_linkage_15m": 0.35, "stock_strength": 0.25, "macd_5m": 0.15, "bond_momentum": 0.10, "liquidity": 0.10, "premium": 0.05},
            "bond_ma_pullback": {"kdj_15m": 0.25, "rebound": 0.20, "macd_acceleration_15m": 0.20, "premium": 0.15, "volume": 0.10, "liquidity": 0.10},
        }
        maxima = {
            "liquidity": 15.0, "stock_strength": 12.0, "bond_momentum": 8.0,
            "premium": 12.0, "rebound": 10.0, "volume": 10.0,
            "kdj_15m": 12.0, "macd_acceleration_15m": 10.0,
            "macd_5m": 6.0, "stock_linkage_15m": 5.0,
        }
        ranked = self.rank_candidates(self.fetch_spot(), limit=100)
        candidates = ranked.get("candidates") or []
        if len(candidates) < 2:
            raise FusionPortfolioBacktestError(
                "符合硬性风控和15分钟MACD红区要求的候选不足2只，无法进行多策略组合回归"
            )
        cash = float(body.get("cash", 100000))
        max_positions = int(body.get("max_positions", 5))
        max_position_pct = float(body.get("max_position_pct", 0.2))
        max_total_exposure = float(body.get("max_total_exposure", 0.95))
        if not 1000 <= cash <= 100_000_000 or not 1 <= max_positions <= 10:
            raise FusionPortfolioBacktestError("初始资金或最大持仓数不合法")
        if not 0.01 <= max_position_pct <= 1 or not 0.01 <= max_total_exposure <= 1:
            raise FusionPortfolioBacktestError("单券仓位或总仓位上限不合法")
        runs, failures = [], []
        for preset in self.presets:
            strategy_id = preset["strategy_id"]
            weights = selector_weights[strategy_id]

            def selector_score(item):
                parts = item.get("score_parts") or {}
                return sum(
                    min(1.0, max(0.0, float(parts.get(key) or 0) / maxima[key])) * weight
                    for key, weight in weights.items()
                )

            selected = sorted(candidates, key=lambda item: (-selector_score(item), str(item.get("code"))))[:10]
            codes = [str(item["code"]) for item in selected]
            if len(codes) < 2:
                failures.append({"strategy_id": strategy_id, "reason": "独立选股候选不足2只"})
                continue
            definition = self.catalog.get(strategy_id)
            if not definition:
                failures.append({"strategy_id": strategy_id, "reason": "内置策略版本尚未初始化"})
                continue
            portfolio = self.portfolio({
                "strategy_id": strategy_id, "version": int(definition["version"]),
                "codes": codes, "cash": cash, "max_positions": max_positions,
                "max_position_pct": max_position_pct,
                "max_total_exposure": max_total_exposure,
            })
            if not isinstance(portfolio, dict) or not isinstance(portfolio.get("metrics"), dict):
                failures.append({
                    "strategy_id": strategy_id,
                    "reason": portfolio.get("error") if isinstance(portfolio, dict) else "组合回归未返回指标",
                })
                continue
            metrics = dict(portfolio["metrics"])
            metrics["closed_trades"] = int(metrics.get("trades") or 0)
            metrics["account_initial_cash"] = cash
            runs.append({
                "strategy_id": strategy_id, "strategy_version": int(definition["version"]),
                "strategy_name": preset["name"], "selector_name": preset["name"] + "选股模型",
                "selected_codes": codes,
                "selected_candidates": [
                    {"code": item["code"], "name": item.get("name"),
                     "score": round(selector_score(item) * 100, 2),
                     "score_parts": item.get("score_parts")}
                    for item in selected
                ],
                "metrics": metrics,
                "sample_status": "可初步比较" if metrics["closed_trades"] >= 20 else "样本不足（少于20笔平仓）",
                "rank_eligible": metrics["closed_trades"] >= 20,
                "risk_adjusted_score": round(
                    float(metrics.get("total_return") or 0)
                    - abs(float(metrics.get("max_drawdown") or 0)), 4),
                "data_ranges": portfolio.get("data_ranges", {}),
                "skipped": portfolio.get("skipped", []),
                "trades": portfolio.get("trades", []),
                "equity": portfolio.get("equity", {}),
                "universe_model": "same_snapshot_strategy_specific_top10",
            })
        runs.sort(key=lambda item: (
            not item["rank_eligible"], -item["risk_adjusted_score"],
            -int(item["metrics"].get("closed_trades") or 0),
        ))
        for rank, item in enumerate(runs, 1):
            item["rank"] = rank
        return {
            "runs": runs, "failures": failures,
            "candidate_count": len(candidates), "candidate_as_of": ranked.get("as_of"),
            "candidate_rule_version": ranked.get("rule_version"),
            "comparison": {
                "initial_cash_per_strategy": cash, "max_positions": max_positions,
                "max_position_pct": max_position_pct, "max_total_exposure": max_total_exposure,
                "cost_model": "BOND_COST",
                "fill_rule": "signal_after_bar_close_next_executable_open",
                "ranking_rule": "total_return_minus_absolute_max_drawdown",
            },
            "caveat": "各策略在同一份当前候选快照上按不同权重独立选10只；历史价格区间来自本地可用分钟线。该实验尚非严格历史时点选股回放，不能消除幸存者偏差；组合撮合当前不模拟部分成交和成交量参与率，不能代替完整成交约束验收；必须结合历史股票池快照、完整成交模型和滚动样本外验证后才能判断策略优劣。",
        }

    def walk_forward(self, body: Mapping[str, Any]) -> dict:
        strategy_id, definition = self._definition(body)
        codes = self._codes(body, "滚动样本外验证至少选择2只可转债")
        execution = definition["execution"]
        frames, stock_frames, skipped = self._load_data(codes)
        if len(frames) < 2:
            raise FusionPortfolioBacktestError(f"有效转债不足2只（跳过：{';'.join(skipped)}）")
        result = self.run_walk_forward(
            frames, stock_frames, list(frames), definition["config"],
            cash=float(body.get("cash", execution["cash"])),
            stop_loss=float(execution["stop_loss"]),
            take_profit=float(execution["take_profit"]),
            max_hold_bars=int(execution["max_hold_bars"]),
            intraday_only=bool(execution.get("intraday_only", True)),
            n_splits=int(body.get("n_splits", 4)),
            initial_history_ratio=float(body.get("initial_history_ratio", 0.5)),
            max_positions=int(body.get("max_positions", 5)),
            max_position_pct=float(body.get("max_position_pct", 0.2)),
            max_total_exposure=float(body.get("max_total_exposure", 0.95)),
        )
        result.update({
            "strategy_id": strategy_id, "strategy_version": definition["version"],
            "strategy_name": definition["name"], "codes": list(frames),
            "skipped": skipped,
        })
        return result

    def market_regimes(self, body: Mapping[str, Any]) -> dict:
        strategy_id, definition = self._definition(body)
        codes = self._codes(body, "市场状态分析至少选择2只可转债")
        index_code = str(body.get("index_code", "000001")).strip()
        if index_code not in ("000001", "399006"):
            raise FusionPortfolioBacktestError("指数代码仅支持000001上证指数或399006创业板指")
        index_bars = self.fetch_index_bars(index_code, "daily")
        if index_bars is None or len(index_bars) < 30:
            raise FusionPortfolioBacktestError(f"指数{index_code}日线数据不足30个交易日")
        frames, stock_frames, skipped = self._load_data(codes)
        if len(frames) < 2:
            raise FusionPortfolioBacktestError(f"有效转债不足2只（跳过：{';'.join(skipped)}）")
        execution = definition["execution"]
        result = self.run_market_regime(
            frames, stock_frames, list(frames), definition["config"], index_bars,
            cash=float(body.get("cash", execution["cash"])),
            stop_loss=float(execution["stop_loss"]),
            take_profit=float(execution["take_profit"]),
            max_hold_bars=int(execution["max_hold_bars"]),
            intraday_only=bool(execution.get("intraday_only", True)),
            max_positions=int(body.get("max_positions", 5)),
            max_position_pct=float(body.get("max_position_pct", 0.2)),
            max_total_exposure=float(body.get("max_total_exposure", 0.95)),
        )
        result.update({
            "strategy_id": strategy_id, "strategy_version": definition["version"],
            "strategy_name": definition["name"], "index_code": index_code,
            "skipped": skipped,
        })
        return result

    def regime_matrix(self, body: Mapping[str, Any]) -> dict:
        strategy_id, definition = self._definition(body)
        codes = self._codes(body, "矩阵实验至少选择2只可转债")
        index_code = str(body.get("index_code", "000001")).strip()
        if index_code not in ("000001", "399006"):
            raise FusionPortfolioBacktestError("指数代码仅支持000001上证指数或399006创业板指")
        index_bars = self.fetch_index_bars(index_code, "daily")
        if index_bars is None or len(index_bars) < 60:
            raise FusionPortfolioBacktestError(f"指数{index_code}日线数据不足60个交易日")
        frames, stock_frames, skipped = self._load_data(codes)
        if len(frames) < 2:
            raise FusionPortfolioBacktestError(f"有效转债不足2只（跳过：{';'.join(skipped)}）")
        result = self.run_regime_matrix(
            frames, stock_frames, list(frames), definition["config"], index_bars,
            cash=float(body.get("cash", definition["execution"]["cash"])),
            max_variants=int(body.get("max_variants", 6)),
            n_splits=int(body.get("n_splits", 3)),
            initial_history_ratio=float(body.get("initial_history_ratio", 0.5)),
            max_positions=int(body.get("max_positions", 5)),
            max_position_pct=float(body.get("max_position_pct", 0.2)),
            max_total_exposure=float(body.get("max_total_exposure", 0.95)),
        )
        result.update({
            "strategy_id": strategy_id, "strategy_version": definition["version"],
            "strategy_name": definition["name"], "index_code": index_code,
            "skipped": skipped,
        })
        return result

    def cost_stress(self, body: Mapping[str, Any]) -> dict:
        from dataclasses import replace

        strategy_id, definition = self._definition(body)
        codes = self._codes(body, "成本压力测试至少选择2只可转债")
        execution = definition["execution"]
        cash = float(body.get("cash", execution["cash"]))
        if not 1000 <= cash <= 100_000_000:
            raise FusionPortfolioBacktestError("组合资金需在1000~1亿元之间")
        frames, stock_frames, skipped = self._load_data(codes)
        prepared, overrides, linkage, ranges = self._prepared_signals(definition, frames, stock_frames)
        if len(prepared) < 2:
            raise FusionPortfolioBacktestError(f"有效转债不足2只（跳过：{';'.join(skipped)}）")
        params = self._minute_params(float(execution["stop_loss"]), float(execution["take_profit"]))
        max_positions = int(body.get("max_positions", 5))
        max_position_pct = float(body.get("max_position_pct", 0.2))
        max_total_exposure = float(body.get("max_total_exposure", 0.95))
        scenarios = []
        for multiplier in (1.0, 1.5, 2.0):
            stress_cost = replace(
                self.bond_cost,
                commission=self.bond_cost.commission * multiplier,
                min_commission=self.bond_cost.min_commission * multiplier,
                slippage=self.bond_cost.slippage * multiplier,
            )
            result = self.run_portfolio(
                prepared, params, "off", cash, None, None, 48 * 242,
                max_positions=max_positions, max_position_pct=max_position_pct,
                max_total_exposure=max_total_exposure, signal_overrides=overrides,
                max_hold_bars=int(execution["max_hold_bars"]),
                intraday_only=bool(execution.get("intraday_only", True)),
                cost=stress_cost,
            )
            scenarios.append({
                "cost_multiplier": multiplier,
                "commission": stress_cost.commission,
                "slippage": stress_cost.slippage,
                "metrics": result["metrics"],
                "trades": len(result["trades"]),
                "benchmark_buy_hold": result["significance"]["benchmark_buy_hold"],
                "max_exposure": result["account"]["max_exposure_seen"],
                "rejected_entries": result["account"]["rejected_entries"],
            })
        return {
            "strategy_id": strategy_id, "strategy_version": definition["version"],
            "strategy_name": definition["name"], "codes": list(prepared),
            "skipped": skipped, "stock_linkage": linkage,
            "data_ranges": ranges, "scenarios": scenarios,
            "note": "各成本场景使用完全相同的历史行情和信号，仅按倍数提高佣金与滑点；不重新优化策略参数。",
        }

    def _minute_params(self, stop_loss: float, take_profit: float):
        return with_parameter_overrides(
            self.minute_params,
            stop_loss=stop_loss,
            take_profit=take_profit,
        )



__all__ = ["FusionPortfolioBacktestError", "FusionPortfolioBacktestService"]
