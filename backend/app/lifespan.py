"""ASGI lifespan adapter for the existing process-level service supervisor."""
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Start managed services once per ASGI lifespan and stop them on shutdown.

    The service supervisor remains the compatibility boundary during P1. Its
    worker implementations will be extracted in a later phase after lifecycle
    and failure-rollback behavior has dedicated parity coverage.
    """
    from app.worker_supervisor import start_background_services, stop_background_services

    started_here = start_background_services()
    try:
        yield
    finally:
        if started_here:
            stop_background_services()
