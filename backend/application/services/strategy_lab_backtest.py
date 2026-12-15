"""Application use cases for registry-driven multi-bond strategy validation."""
from __future__ import annotations

import math
from typing import Any, Mapping


class StrategyLabRequestError(ValueError):
    """A user-correctable request validation error; API text remains unprefixed."""


class StrategyLabBacktestService:
    def __init__(self, *, strategy_registry: Any, fetch_bond_daily: Any,
                 fetch_bond_kline: Any, fetch_index_kline: Any,
                 bond_stock_mapping: Any, fetch_stock_kline: Any,
                 macro_history: Any, optimization_service: Any = None,
                 logger: Any = None) -> None:
        self._registry = strategy_registry
        self._fetch_daily = fetch_bond_daily
        self._fetch_minute = fetch_bond_kline
        self._fetch_index = fetch_index_kline
        self._stock_mapping = bond_stock_mapping
        self._fetch_stock = fetch_stock_kline
        self._macro_history = macro_history
        self._logger = logger
        self._optimization = optimization_service

    def registry_payload(self):
        return self._registry.registry_payload()

    @staticmethod
    def _parse_codes(raw: Any, max_n: int = 10) -> tuple[list[str], str | None]:
        if isinstance(raw, (list, tuple)):
            codes = [str(code).strip() for code in raw if str(code).strip()]
        else:
            codes = [code.strip() for code in str(raw).replace("，", ",").split(",") if code.strip()]
        if not codes:
            return [], "请至少提供 1 个转债代码"
        if len(codes) > max_n:
            return [], f"一次最多 {max_n} 只转债（当前 {len(codes)} 只）"
        bad = [code for code in codes if not (len(code) == 6 and code.isdigit())]
        if bad:
            return [], f"代码必须是6位数字：{'、'.join(bad)}"
        return codes, None

    def _load_data(self, spec: Any, codes: list[str]) -> tuple[dict, list]:
        data, skipped = {}, []
        for code in codes:
            try:
                frame = (
                    self._fetch_daily(code) if spec.timeframe == "daily"
                    else self._fetch_minute(code, spec.timeframe)
                )
            except Exception as exc:
                if self._logger:
                    self._logger.warning("策略 %s：%s 数据获取失败，已跳过：%s", spec.key, code, exc)
                skipped.append(code)
                continue
            if frame is None or len(frame) < 40:
                skipped.append(code)
                continue
            data[code] = frame
        return data, skipped

    def _context_map(self, spec: Any, codes: list[str], need_stock: bool) -> dict:
        index_min = None
        if spec.timeframe != "daily":
            try:
                index_min = self._fetch_index("000001", spec.timeframe)
            except Exception as exc:
                if self._logger:
                    self._logger.warning(
                        "策略 %s：大盘 %s 线获取失败，关联确认降级：%s",
                        spec.key, spec.timeframe, exc,
                    )
        macro_frame = None
        if getattr(spec, "needs_macro", False):
            try:
                macro_frame = self._macro_history()
                if macro_frame is None or macro_frame.empty:
                    macro_frame = None
            except Exception as exc:
                if self._logger:
                    self._logger.warning("策略 %s：宏观状态计算失败，降级为不过滤：%s", spec.key, exc)
        context = {}
        for code in codes:
            stock_min = None
            if need_stock:
                try:
                    stock_code = self._stock_mapping(code).get("stock_code")
                    stock_min = self._fetch_stock(stock_code, spec.timeframe) if stock_code else None
                except Exception as exc:
                    if self._logger:
                        self._logger.debug("策略 %s：%s 正股分钟线获取失败：%s", spec.key, code, exc)
            context[code] = {
                "index_min": index_min, "stock_min": stock_min, "macro": macro_frame,
            }
        return context

    def history(self, limit: int = 20) -> dict[str, Any]:
        try:
            bounded_limit = int(limit)
        except (TypeError, ValueError) as exc:
            raise StrategyLabRequestError("历史记录数量必须是有效整数") from exc
        return {"runs": self._registry.list_opt_runs(bounded_limit)}

    def optimize(self, body: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(body, Mapping):
            raise StrategyLabRequestError("请求体必须是对象")
        key = str(body.get("strategy", "")).strip()
        if key not in self._registry.STRATEGIES:
            raise StrategyLabRequestError(f"未知策略：{key or '（空）'}")
        spec = self._registry.STRATEGIES[key]
        if not spec.optimizable:
            raise StrategyLabRequestError(f"{spec.name} 只做统计验证，不支持自动优化")
        codes, error = self._parse_codes(body.get("codes", ""), max_n=6)
        if error:
            raise StrategyLabRequestError(error)
        try:
            cash = float(body.get("cash", 100000))
            split = float(body.get("split", 0.7))
            max_evals = max(10, min(int(body.get("max_evals", 60)), 120))
        except (TypeError, ValueError) as exc:
            raise StrategyLabRequestError(f"优化参数不合法：{exc}") from exc
        if not math.isfinite(cash) or cash < 1000:
            raise StrategyLabRequestError("资金需 >= 1000")
        if not 0.5 <= split <= 0.9:
            raise StrategyLabRequestError("训练占比 split 需在 0.5~0.9 之间")
        data, skipped = self._load_data(spec, codes)
        if not data:
            raise StrategyLabRequestError(f"有效数据不足（跳过：{','.join(skipped) or '全部'}）")
        context = self._context_map(
            spec, list(data), need_stock=(key in ("t0_turn", "daily_vol_breakout")),
        )
        if self._optimization is None:
            raise RuntimeError("Strategy Lab optimization service is not configured")
        result = self._optimization.optimize(
            key, data, cash=cash, split=split, ctx_map=context, max_evals=max_evals,
        )
        result["skipped"] = skipped
        if not result.get("error"):
            try:
                result["run_id"] = self._registry.save_opt_run(result, list(data))
            except Exception as exc:
                if self._logger:
                    self._logger.warning("优化结果落库失败（不影响结果返回）：%s", exc)
        return result

    def walk_forward(self, body: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(body, Mapping):
            raise StrategyLabRequestError("请求体必须是对象")
        key = str(body.get("strategy", "")).strip()
        if key not in self._registry.STRATEGIES:
            raise StrategyLabRequestError(f"未知策略：{key or '（空）'}")
        spec = self._registry.STRATEGIES[key]
        if not spec.optimizable or spec.kind != "trade":
            raise StrategyLabRequestError(f"{spec.name} 不支持交易类 Walk-forward")
        codes, error = self._parse_codes(body.get("codes", ""), max_n=6)
        if error:
            raise StrategyLabRequestError(error)
        try:
            cash = float(body.get("cash", 100000))
            n_splits = int(body.get("n_splits", 4))
            initial_train_ratio = float(body.get("initial_train_ratio", 0.5))
            max_evals = max(10, min(int(body.get("max_evals", 20)), 60))
        except (TypeError, ValueError) as exc:
            raise StrategyLabRequestError(f"Walk-forward 参数不合法：{exc}") from exc
        if not math.isfinite(cash) or cash < 1000:
            raise StrategyLabRequestError("资金需 >= 1000")
        if not 2 <= n_splits <= 8:
            raise StrategyLabRequestError("滚动窗口数需在2~8之间")
        if not 0.4 <= initial_train_ratio <= 0.8:
            raise StrategyLabRequestError("初始训练占比需在0.4~0.8之间")
        data, skipped = self._load_data(spec, codes)
        if not data:
            raise StrategyLabRequestError(f"有效数据不足（跳过：{','.join(skipped) or '全部'}）")
        context = self._context_map(
            spec, list(data), need_stock=(key in ("t0_turn", "daily_vol_breakout")),
        )
        if self._optimization is None:
            raise RuntimeError("Strategy Lab optimization service is not configured")
        result = self._optimization.walk_forward(
            key, data, cash=cash, ctx_map=context, max_evals=max_evals,
            n_splits=n_splits, initial_train_ratio=initial_train_ratio,
        )
        result["skipped"] = skipped
        return result

    def run(self, body: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(body, Mapping):
            raise StrategyLabRequestError("请求体必须是对象")
        key = str(body.get("strategy", "")).strip()
        if key not in self._registry.STRATEGIES:
            raise StrategyLabRequestError(f"未知策略：{key or '（空）'}")
        spec = self._registry.STRATEGIES[key]
        codes, error = self._parse_codes(body.get("codes", ""))
        if error:
            raise StrategyLabRequestError(error)
        try:
            cash = float(body.get("cash", 100000))
        except (TypeError, ValueError) as exc:
            raise StrategyLabRequestError("回测资金必须是有效数字") from exc
        if not math.isfinite(cash) or not 1000 <= cash <= 100_000_000:
            raise StrategyLabRequestError("回测资金需在 1000~1亿元之间")
        params = body.get("params") or {}
        if not isinstance(params, dict):
            raise StrategyLabRequestError("策略参数 params 必须是对象")
        data, skipped = self._load_data(spec, codes)
        if not data:
            raise StrategyLabRequestError(f"有效数据不足（跳过：{','.join(skipped) or '全部'}）")
        context = self._context_map(
            spec, list(data),
            need_stock=(key in ("t0_turn", "daily_vol_breakout")),
        )
        result = self._registry.run_spec_multi(
            key, data, params=params, ctx_map=context, cash=cash,
        )
        result["skipped"] = skipped
        return result


__all__ = ["StrategyLabBacktestService", "StrategyLabRequestError"]
