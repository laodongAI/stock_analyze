"""Application-level assembly for legacy V1 store services.

The compatibility store module remains a thin facade. Dependencies are supplied
as factories so a DB_PATH switch is observed by subsequent operations rather
than captured as a stale connection or database filename.
"""
from __future__ import annotations

from typing import Any, Callable


class V1StoreServiceRegistry:
    """Compose V1 application services without owning persistence details."""

    def __init__(
        self,
        *,
        repository_factory: Any,
        database_path: Callable[[], str],
        logger: Any,
        unit_of_work_factory: Callable[[], Any],
    ) -> None:
        self._repositories = repository_factory
        self._database_path = database_path
        self._logger = logger
        self._unit_of_work_factory = unit_of_work_factory
        self._dynamic_backtest_pools = None
        self._dynamic_backtest_pools_path: str | None = None

    def dynamic_backtest_pools(self):
        """Return the lazy dynamic-pool service using the current DB path."""
        current_path = self._database_path()
        if (
            self._dynamic_backtest_pools is None
            or self._dynamic_backtest_pools_path != current_path
        ):
            from application.services.dynamic_backtest_pools import (
                DynamicBacktestPoolService,
            )

            self._dynamic_backtest_pools = DynamicBacktestPoolService(
                self._repositories.dynamic_backtest_pools(),
                logger=self._logger,
                unit_of_work_factory=self._unit_of_work_factory,
            )
            self._dynamic_backtest_pools_path = current_path
        return self._dynamic_backtest_pools

    def universe_sync(self, *, universe_repository: Any, mapping_repository: Any):
        """Build the universe sync application service from explicit adapters."""
        from application.services.universe_sync import UniverseSyncService

        return UniverseSyncService(universe_repository, mapping_repository)


__all__ = ["V1StoreServiceRegistry"]
