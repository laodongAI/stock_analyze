"""ASGI lifespan adapter for the canonical application worker supervisor."""
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Start managed services once per ASGI lifespan and stop them on shutdown.

    The supervisor reports whether this lifespan started the workers. Only the
    lifespan that acquired ownership performs shutdown; pre-existing workers
    are left untouched.
    """
    from app.worker_supervisor import start_background_services, stop_background_services

    started_here = start_background_services()
    try:
        yield
    finally:
        if started_here:
            stop_background_services()
