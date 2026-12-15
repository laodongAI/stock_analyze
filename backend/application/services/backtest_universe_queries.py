"""Application queries and use cases for persisted V1 backtest universes."""
from __future__ import annotations

from typing import Any, Callable


class BacktestUniverseQueryService:
    def __init__(self, *, bond_queries: Any, pool_repository: Any,
                 dynamic_pool_service: Any, last_trading_day: Callable) -> None:
        self._bonds = bond_queries
        self._pools = pool_repository
        self._dynamic = dynamic_pool_service
        self._last_trading_day = last_trading_day

    def search_profiles(self, query: str, status: str, page: int, page_size: int):
        return self._bonds.search_bond_profiles(query, status, page, page_size)

    def coverage(self, status: str):
        return self._bonds.bond_daily_coverage(status)

    def coverage_range(self, start_date: str, end_date: str, status: str,
                       codes: list[str] | None = None):
        return self._bonds.bond_daily_coverage_range(start_date, end_date, status, codes)

    def list_codes(self, status: str):
        return self._pools.list_backtest_universe_codes(status)

    def save_dynamic_pool(self, name: str, filters: dict, pool_id: str | None = None):
        return self._dynamic.save_rule(name, filters, pool_id)

    def evaluate_dynamic_pool(self, pool_id: str, snapshot_date: str, *, persist: bool = False):
        return self._dynamic.evaluate(pool_id, snapshot_date, persist)

    def list_pools(self):
        return self._pools.list_backtest_universe_pools()

    def save_pool(self, name: str, codes: list[str], pool_id: str | None = None):
        return self._pools.save_backtest_universe_pool(name, codes, pool_id)

    def get_pool(self, pool_id: str, as_of_date: str | None = None):
        return self._pools.get_backtest_universe_pool(pool_id, as_of_date)

    def list_pool_snapshots(self, pool_id: str, start_date: str, end_date: str):
        return self._pools.list_backtest_universe_pool_snapshots(pool_id, start_date, end_date)

    def trading_dates(self, start_date: str, end_date: str):
        return self._pools.list_bond_daily_trading_dates(start_date, end_date)

    def delete_pool(self, pool_id: str) -> bool:
        return bool(self._pools.delete_backtest_universe_pool(pool_id))

    def last_trading_day(self):
        return self._last_trading_day()


__all__ = ["BacktestUniverseQueryService"]
