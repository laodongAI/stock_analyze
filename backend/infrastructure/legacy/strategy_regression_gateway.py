"""Infrastructure bridge for legacy V1 strategy-regression data and engine APIs.

This adapter is intentionally the only new Application-facing boundary that
knows the historical stock_analysis modules. It can be replaced without
changing the regression use case or HTTP contract.
"""
from __future__ import annotations

from typing import Any


class LegacySharedStrategyRegressionGateway:
    def load_strategy(self, strategy_id: str, version: int) -> dict[str, Any] | None:
        from stock_analysis import store
        return store.get_fusion_strategy(strategy_id, version)

    def load_market_inputs(self, code: str) -> dict[str, Any]:
        from stock_analysis.bonds import (
            bond_stock_mapping, fetch_bond_daily, fetch_bond_kline,
            fetch_index_kline,
        )
        from stock_analysis.data import fetch_stock_kline

        bond_1m = fetch_bond_kline(code, "1")
        stock_1m = None
        try:
            stock_code = bond_stock_mapping(code).get("stock_code")
            if stock_code:
                stock_1m = fetch_stock_kline(stock_code, "1")
        except Exception:
            stock_1m = None
        try:
            market_5m = fetch_index_kline("399006", "5")
            market_15m = fetch_index_kline("399006", "15")
        except Exception:
            market_5m = market_15m = None
        try:
            previous_day = fetch_bond_kline(code, "15")
        except Exception:
            previous_day = None
        daily_bars = fetch_bond_daily(code)
        return {
            "bond_1m": bond_1m, "stock_1m": stock_1m,
            "market_5m": market_5m, "market_15m": market_15m,
            "previous_day": previous_day, "daily_bars": daily_bars,
        }

    def load_profile(self, code: str) -> tuple[Any, Any]:
        from app.dependencies import get_v1_backtest_read_service
        profile = get_v1_backtest_read_service().get_bond_profile(code)
        return (profile[0], profile[1]) if profile else (None, None)

    def load_method_config(self, strategy_id: str, version: int):
        from stock_analysis import paper_methods
        from app.dependencies import get_v1_backtest_read_service
        paper_methods.ensure_schema()
        return get_v1_backtest_read_service().get_paper_method_config(strategy_id, version)

    def execute(self, bond_1m, **kwargs):
        from stock_analysis.strategy_regression import run_intraday_regression
        return run_intraday_regression(bond_1m, **kwargs)

    def record(self, kind: str, codes: str, period: str, metrics: dict,
               strategy: str | None, detail: dict | None) -> None:
        from app.dependencies import get_v1_backtest_history_service
        get_v1_backtest_history_service().record(
            kind, codes, period, metrics or {}, strategy=strategy, detail=detail,
        )


__all__ = ["LegacySharedStrategyRegressionGateway"]
