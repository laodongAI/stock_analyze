"""Application-scoped PostgreSQL pool accessors.

The pool is optional during the SQLite-to-PostgreSQL transition. Once configured,
it is created and owned by the ASGI lifespan; request dependencies only borrow
its Unit of Work factory and never manage pool lifetime.
"""
from __future__ import annotations

import os
from typing import Any

from fastapi import HTTPException, Request

from infrastructure.persistence.postgres import PostgresConnectionPool


def create_postgres_pool_from_environment(
    environ: dict[str, str] | None = None,
    *,
    pool_factory: Any | None = None,
) -> PostgresConnectionPool | None:
    """Build a pool when SA_POSTGRES_DSN is configured; otherwise stay SQLite-only."""
    values = os.environ if environ is None else environ
    dsn = values.get("SA_POSTGRES_DSN", "").strip()
    if not dsn:
        return None
    min_size = int(values.get("SA_POSTGRES_POOL_MIN_SIZE", "1"))
    max_size = int(values.get("SA_POSTGRES_POOL_MAX_SIZE", "10"))
    timeout = float(values.get("SA_POSTGRES_POOL_TIMEOUT", "5"))
    kwargs = {
        "min_size": min_size,
        "max_size": max_size,
        "timeout": timeout,
    }
    if pool_factory is not None:
        kwargs["pool_factory"] = pool_factory
    return PostgresConnectionPool(dsn, **kwargs)


def get_postgres_pool(request: Request) -> PostgresConnectionPool:
    """FastAPI dependency for repositories that require the configured pool."""
    pool = getattr(request.app.state, "postgres_pool", None)
    if pool is None:
        raise HTTPException(
            status_code=503,
            detail="PostgreSQL primary store is not configured for this instance",
        )
    return pool


def get_postgres_unit_of_work(request: Request):
    """Return a fresh transaction scope backed by the lifespan-owned pool."""
    return get_postgres_pool(request).unit_of_work()


__all__ = [
    "create_postgres_pool_from_environment",
    "get_postgres_pool",
    "get_postgres_unit_of_work",
]
