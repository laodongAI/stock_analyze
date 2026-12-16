"""ASGI lifespan adapter for application services and shared infrastructure."""
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Own PostgreSQL pool and background-service lifetimes per ASGI process.

    PostgreSQL remains optional while legacy SQLite repositories are being
    migrated. If SA_POSTGRES_DSN is present, startup fails fast when the pool
    cannot be opened; requests must not silently fall back to SQLite.
    """
    from app.postgres import create_postgres_pool_from_environment
    from app.worker_supervisor import start_background_services, stop_background_services

    postgres_pool = create_postgres_pool_from_environment()
    started_here = False
    try:
        if postgres_pool is not None:
            postgres_pool.open()
            app.state.postgres_pool = postgres_pool
        started_here = start_background_services()
        yield
    finally:
        try:
            if started_here:
                stop_background_services()
        finally:
            if postgres_pool is not None:
                try:
                    postgres_pool.close()
                finally:
                    if hasattr(app.state, "postgres_pool"):
                        del app.state.postgres_pool
