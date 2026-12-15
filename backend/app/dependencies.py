"""Application composition root for V1 persistence adapters and services."""
from __future__ import annotations

from typing import Any, Callable

from application.services.v1_store_service_registry import V1StoreServiceRegistry
from infrastructure.persistence.v1_repository_factory import V1RepositoryFactory


def create_v1_store_services(
    *,
    connection_factory: Callable[[], Any],
    database_path: Callable[[], str],
    logger: Any,
    is_trading_day: Callable,
    is_calendar_loaded: Callable,
    last_trading_day: Callable,
    row_to_dict: Callable,
    unit_of_work_factory: Callable[[], Any],
) -> tuple[V1RepositoryFactory, V1StoreServiceRegistry]:
    """Compose concrete V1 repositories and their application service registry.

    The legacy stock_analysis.store module supplies compatibility callbacks;
    it no longer constructs infrastructure repositories or the service registry.
    """
    repositories = V1RepositoryFactory(
        connection_factory=connection_factory,
        database_path=database_path,
        logger=logger,
        is_trading_day=is_trading_day,
        is_calendar_loaded=is_calendar_loaded,
        last_trading_day=last_trading_day,
        row_to_dict=row_to_dict,
    )
    services = V1StoreServiceRegistry(
        repository_factory=repositories,
        database_path=database_path,
        logger=logger,
        unit_of_work_factory=unit_of_work_factory,
    )
    return repositories, services


__all__ = ["create_v1_store_services"]
