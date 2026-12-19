"""Composition root for V1 SQLite repositories.

The legacy store module remains a compatibility facade. This infrastructure
factory owns concrete repository construction while receiving runtime-bound
connection, path and calendar policies from its caller.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from infrastructure.persistence.repositories.v1_universe import SQLiteV1UniverseRepository
from infrastructure.persistence.repositories.v1_bond_profiles import SQLiteV1BondProfileRepository
from infrastructure.persistence.repositories.v1_market_bars import SQLiteV1MarketBarRepository
from infrastructure.persistence.repositories.v1_snapshots import SQLiteV1SnapshotRepository
from infrastructure.persistence.repositories.v1_market_ticks import SQLiteV1MarketTickRepository
from infrastructure.persistence.repositories.v1_fusion_strategies import SQLiteV1FusionStrategyRepository
from infrastructure.persistence.repositories.v1_sync_state import SQLiteV1SyncStateRepository
from infrastructure.persistence.repositories.v1_dynamic_backtest_pools import SQLiteV1DynamicBacktestPoolRepository
from infrastructure.persistence.repositories.v1_backtest_pools import SQLiteV1BacktestPoolRepository
from infrastructure.persistence.repositories.v1_bond_queries import SQLiteV1BondQueryRepository
from infrastructure.persistence.repositories.v1_store_status import SQLiteV1StoreStatusRepository
from infrastructure.persistence.repositories.v1_alert_history import SQLiteV1AlertHistoryRepository
from infrastructure.persistence.repositories.v1_bond_terms import SQLiteV1BondTermsRepository
from infrastructure.persistence.repositories.v1_backtest_history import SQLiteV1BacktestHistoryRepository
from infrastructure.persistence.repositories.v1_backtest_reads import SQLiteV1BacktestReadRepository


class V1RepositoryFactory:
    """Build V1 repositories with one dynamic connection and database identity."""

    def __init__(
        self, *, connection_factory: Callable, database_path: Callable[[], str],
        logger, is_trading_day: Callable, is_calendar_loaded: Callable,
        last_trading_day: Callable, row_to_dict: Callable,
    ) -> None:
        self._connection_factory = connection_factory
        self._database_path = database_path
        self._logger = logger
        self._is_trading_day = is_trading_day
        self._is_calendar_loaded = is_calendar_loaded
        self._last_trading_day = last_trading_day
        self._row_to_dict = row_to_dict

    def backtest_reads(self):
        return SQLiteV1BacktestReadRepository(self._connection_factory)

    def backtest_history(self):
        return SQLiteV1BacktestHistoryRepository(self._connection_factory)

    def bond_terms(self):
        return SQLiteV1BondTermsRepository(self._connection_factory)

    def alert_history(self):
        return SQLiteV1AlertHistoryRepository(
            self._connection_factory, self._row_to_dict,
            snapshot_directory=Path(self._database_path()).parent / "alert_snapshots",
        )

    def universe(self):
        return SQLiteV1UniverseRepository(self._connection_factory)

    def bond_profiles(self):
        return SQLiteV1BondProfileRepository(self._connection_factory)

    def market_bars(self):
        return SQLiteV1MarketBarRepository(self._connection_factory)

    def snapshots(self):
        return SQLiteV1SnapshotRepository(self._connection_factory, logger=self._logger)

    def store_status(self, database_path: str, tick_retain_days: int):
        return SQLiteV1StoreStatusRepository(
            connection_factory=self._connection_factory,
            database_path=database_path,
            tick_retain_days=tick_retain_days,
        )

    def market_ticks(self):
        return SQLiteV1MarketTickRepository(self._connection_factory)

    def fusion_strategies(self):
        return SQLiteV1FusionStrategyRepository(self._connection_factory, logger=self._logger)

    def sync_state(self):
        return SQLiteV1SyncStateRepository(self._connection_factory)

    def dynamic_backtest_pools(self):
        return SQLiteV1DynamicBacktestPoolRepository(self._connection_factory)

    def backtest_pools(self):
        return SQLiteV1BacktestPoolRepository(self._connection_factory)

    def bond_queries(self):
        return SQLiteV1BondQueryRepository(
            connection_factory=self._connection_factory,
            is_trading_day=self._is_trading_day,
            is_calendar_loaded=self._is_calendar_loaded,
            last_trading_day=self._last_trading_day,
            row_to_dict=self._row_to_dict,
        )
