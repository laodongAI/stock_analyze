"""Application use cases for oversold-rebound single and portfolio research."""
from __future__ import annotations

from typing import Any, Mapping


class OversoldReboundValidationError(ValueError):
    """User-correctable validation error preserving the legacy API message."""


class OversoldReboundBacktestService:
    def __init__(self, *, fetch_bond_bars: Any, fetch_index_daily: Any,
                 strategy: Any, validate_code: Any, logger: Any = None) -> None:
        self._fetch_bond = fetch_bond_bars
        self._fetch_index = fetch_index_daily
        self._strategy = strategy
        self._validate_code = validate_code
        self._logger = logger

    @staticmethod
    def _cash_and_params(body: Mapping[str, Any]) -> tuple[float, dict]:
        cash = float(body.get("cash", 100000))
        params = body.get("params") or {}
        if not isinstance(params, dict) or not 1000 <= cash <= 100_000_000:
            raise OversoldReboundValidationError("资金或策略参数不合法")
        return cash, params

    def run(self, code: str, body: Mapping[str, Any]):
        cash = float(body.get("cash", 100000))
        if not 1000 <= cash <= 100_000_000:
            raise OversoldReboundValidationError("回测资金需在1000~1亿元之间")
        params = body.get("params") or {}
        if not isinstance(params, dict):
            raise OversoldReboundValidationError("params必须是对象")
        bars = self._fetch_bond(code, "15")
        if bars is None or len(bars) < 100:
            raise OversoldReboundValidationError("该转债15分钟历史行情不足100根，无法完成超跌窗口预热")
        index_daily = self._fetch_index("000001")
        if index_daily is None or index_daily.empty:
            raise OversoldReboundValidationError("指数日线不可用，市场环境过滤失败关闭，本次不执行回测")
        return self._strategy.run_oversold_rebound_backtest(
            bars, index_daily, code, cash=cash, params=params,
        )

    def portfolio(self, body: Mapping[str, Any]):
        raw_codes = body.get("codes", [])
        if isinstance(raw_codes, str):
            codes = [item.strip() for item in raw_codes.replace("，", ",").split(",") if item.strip()]
        elif isinstance(raw_codes, (list, tuple)):
            codes = [str(item).strip() for item in raw_codes if str(item).strip()]
        else:
            raise OversoldReboundValidationError("codes必须是数组或逗号分隔字符串")
        codes = list(dict.fromkeys(codes))
        if not 2 <= len(codes) <= 10:
            raise OversoldReboundValidationError("组合回测需选择2~10只可转债")
        for code in codes:
            error = self._validate_code(code)
            if error:
                raise OversoldReboundValidationError(error)
        cash, params = self._cash_and_params(body)
        index_daily = self._fetch_index("000001")
        if index_daily is None or index_daily.empty:
            raise OversoldReboundValidationError("指数日线不可用，市场环境过滤失败关闭，本次不执行组合回测")
        frames, skipped = {}, []
        for code in codes:
            bars = self._fetch_bond(code, "15")
            if bars is None or len(bars) < 100:
                skipped.append(f"{code}:15分钟行情不足100根")
                continue
            frames[code] = bars
        if len(frames) < 2:
            raise OversoldReboundValidationError(
                f"有效转债不足2只，无法执行共享资金组合回测（跳过：{';'.join(skipped)}）"
            )
        result = self._strategy.run_oversold_rebound_portfolio(
            frames, index_daily, cash=cash, params=params,
            max_positions=int(body.get("max_positions", 5)),
            max_total_exposure=float(body.get("max_total_exposure", 0.80)),
        )
        result["requested_codes"] = codes
        result["skipped"] = skipped
        return result

    def cost_stress(self, code: str, body: Mapping[str, Any]):
        cash, params = self._cash_and_params(body)
        bars = self._fetch_bond(code, "15")
        index_daily = self._fetch_index("000001")
        if bars is None or len(bars) < 100 or index_daily is None or index_daily.empty:
            raise OversoldReboundValidationError("15分钟行情或指数日线不足，无法执行成本压力测试")
        return self._strategy.run_oversold_rebound_cost_stress(
            bars, index_daily, code, cash=cash, params=params,
        )

    def walk_forward(self, code: str, body: Mapping[str, Any]):
        cash, params = self._cash_and_params(body)
        bars = self._fetch_bond(code, "15")
        index_daily = self._fetch_index("000001")
        if bars is None or len(bars) < 200 or index_daily is None or index_daily.empty:
            raise OversoldReboundValidationError("15分钟行情不足200根或指数日线不可用，无法执行样本外验证")
        return self._strategy.run_oversold_rebound_walk_forward(
            bars, index_daily, code, cash=cash, params=params,
            n_splits=int(body.get("n_splits", 3)),
            initial_history_ratio=float(body.get("initial_history_ratio", 0.5)),
        )


__all__ = ["OversoldReboundBacktestService", "OversoldReboundValidationError"]
