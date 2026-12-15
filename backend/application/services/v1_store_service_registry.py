"""Application-level assembly for legacy V1 store services.

The compatibility store module remains a thin facade. Dependencies are supplied
as factories so a DB_PATH switch is observed by subsequent operations rather
than captured as a stale connection or database filename.
"""
from __future__ import annotations

from typing import Any, Callable
import threading
import time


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
        self._repository_instances: dict[str, Any] = {}
        self._repository_paths: dict[str, str] = {}
        self._repository_path_scoped: dict[str, bool] = {}
        self._trading_calendar_loader = None
        self._trading_calendar_loader_key = None
        self._status_cache: tuple[float, str, dict[str, Any]] | None = None
        self._status_lock = threading.RLock()

    def repository(
        self, key: str, factory: Callable[[], Any] | str, *, path_scoped: bool = False,
    ) -> Any:
        """Cache repository adapters here, not in the legacy store facade.

        Most repositories receive a connection factory that reads the active
        DB_PATH on every operation. Repositories whose constructor captures a
        concrete path (e.g. store status) opt into path-scoped recreation.
        """
        if not key or not isinstance(key, str):
            raise ValueError("repository cache key must be a non-empty string")
        current_path = self._database_path() if path_scoped else None
        existing = self._repository_instances.get(key)
        if existing is not None and self._repository_path_scoped.get(key) is path_scoped and (
            not path_scoped or self._repository_paths.get(key) == current_path
        ):
            return existing
        build = getattr(self._repositories, factory) if isinstance(factory, str) else factory
        instance = build()
        self._repository_instances[key] = instance
        if path_scoped and current_path is not None:
            self._repository_paths[key] = current_path
        else:
            self._repository_paths.pop(key, None)
        self._repository_path_scoped[key] = path_scoped
        return instance

    def backtest_read_repository(self):
        """Return the V1 backtest-evidence read repository."""
        return self.repository("backtest_reads", "backtest_reads")

    def backtest_history_repository(self):
        """Return the V1 backtest-history repository through the application registry."""
        return self.repository("backtest_history", "backtest_history")

    def bond_terms_repository(self):
        """Return the V1 bond-terms repository through the application registry."""
        return self.repository("bond_terms", "bond_terms")

    def alert_history_repository(self):
        """Return the V1 alert-history repository through the application registry."""
        return self.repository("alert_history", "alert_history")

    def store_status(self, tick_retain_days: int):
        """Return the store-status adapter bound to the active V1 database path."""
        return self.repository(
            "store_status",
            lambda: self._repositories.store_status(
                self._database_path(), tick_retain_days,
            ),
            path_scoped=True,
        )

    def cached_store_status(self, tick_retain_days: int, *, ttl_seconds: float = 30.0) -> dict[str, Any]:
        """Return cached status for the active V1 database, scoped by its path.

        The cache and its invalidation policy belong to the Application registry;
        the compatibility facade only delegates the read.
        """
        path = self._database_path()
        now = time.monotonic()
        with self._status_lock:
            cached = self._status_cache
            if cached is not None and cached[1] == path and now - cached[0] < ttl_seconds:
                return cached[2]
            value = self.store_status(tick_retain_days).status()
            self._status_cache = (now, path, value)
            return value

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

    def trading_calendar_loader(self, *, provider: Any, build_holiday_dates: Callable):
        """Return the shared Application calendar loader."""
        key = (id(provider), id(build_holiday_dates))
        if self._trading_calendar_loader is None or self._trading_calendar_loader_key != key:
            from application.services.trading_calendar_loader import TradingCalendarLoader

            self._trading_calendar_loader = TradingCalendarLoader(
                provider=provider,
                build_holiday_dates=build_holiday_dates,
                logger=self._logger,
            )
            self._trading_calendar_loader_key = key
        return self._trading_calendar_loader

    def universe_sync(self, *, universe_repository: Any, mapping_repository: Any):
        """Build the universe sync application service from explicit adapters."""
        from application.services.universe_sync import UniverseSyncService

        return UniverseSyncService(universe_repository, mapping_repository)


__all__ = ["V1StoreServiceRegistry"]
