"""Application use case for single-bond multi-rule fusion strategy backtests."""
from __future__ import annotations

from typing import Any, Mapping


class FusionStrategyBacktestService:
    def __init__(self, *, fetch_bond_bars: Any, fetch_stock_bars: Any,
                 bond_stock_mapping: Any, run_backtest: Any, logger: Any = None) -> None:
        self._fetch_bond = fetch_bond_bars
        self._fetch_stock = fetch_stock_bars
        self._mapping = bond_stock_mapping
        self._run = run_backtest
        self._logger = logger

    def run(self, code: str, body: Mapping[str, Any]) -> dict[str, Any]:
        config = body.get("config")
        if not isinstance(config, dict):
            raise ValueError("config必须是融合策略配置对象")
        cash = float(body.get("cash", 100000))
        stop_loss = body.get("stop_loss")
        take_profit = body.get("take_profit")
        max_hold_bars = int(body.get("max_hold_bars", 12))
        intraday_only = body.get("intraday_only", True)
        if not isinstance(intraday_only, bool):
            raise ValueError("intraday_only必须是布尔值")
        bars = self._fetch_bond(code, "5")
        if bars is None or len(bars) < 30:
            raise ValueError("该转债5分钟历史数据不足30根，暂不能执行融合回测")
        stock_bars = None
        try:
            stock_code = self._mapping(code).get("stock_code")
            if stock_code:
                stock_bars = self._fetch_stock(stock_code, "5")
        except Exception:
            if self._logger:
                self._logger.exception("融合回测读取正股分钟行情失败 code=%s", code)
        return self._run(
            bars, code, config, cash=cash, stop_loss=stop_loss,
            take_profit=take_profit, max_hold_bars=max_hold_bars,
            intraday_only=intraday_only, stock_bars=stock_bars,
        )


__all__ = ["FusionStrategyBacktestService"]
