"""Lifecycle ownership and compatibility tests for the app composition layer."""
import json
from pathlib import Path

from app.main import app, create_app
from app.settings import BACKEND_ROOT, DIST_DIR, PROJECT_ROOT
from app import worker_supervisor as state
from server import state as legacy_state
from server.app import (
    BASE_DIR, DIST_DIR as LEGACY_DIST_DIR, app as legacy_app, engine as legacy_engine,
)


def test_legacy_app_import_is_the_canonical_application():
    assert legacy_app is app
    assert legacy_engine is state.engine
    assert legacy_state is state
    assert legacy_state.engine is state.engine
    assert legacy_state.start_background_services is state.start_background_services
    assert Path(BASE_DIR).resolve() == PROJECT_ROOT.resolve()
    assert Path(LEGACY_DIST_DIR).resolve() == DIST_DIR.resolve()


def test_application_paths_keep_runtime_data_outside_backend():
    assert BACKEND_ROOT == PROJECT_ROOT / "backend"
    assert DIST_DIR == BACKEND_ROOT / "server" / "dist"
    assert (PROJECT_ROOT / "data_cache").parent == PROJECT_ROOT


def test_application_factory_registers_existing_api_routes():
    created = create_app()
    routes = {
        (method, route.path)
        for route in created.routes
        for method in getattr(route, "methods", set())
    }
    assert ("GET", "/health") in routes
    assert ("GET", "/") in routes
    assert ("GET", "/api/auth/bootstrap") in routes
    assert ("GET", "/api/v2/strategy/nodes") in routes
    assert ("POST", "/api/v2/strategy/expressions/validate") in routes

    inventory_path = PROJECT_ROOT / "backend" / "inventory" / "http_routes.json"
    inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    expected = {
        (item["method"], item["path"])
        for router in inventory["routers"]
        for item in router["routes"]
    }
    assert expected <= routes


def test_asgi_lifespan_owns_worker_start_and_stop_once(monkeypatch):
    calls = []
    monkeypatch.setattr(state, "start_background_services", lambda: (calls.append("start"), True)[1])
    monkeypatch.setattr(state, "stop_background_services", lambda: calls.append("stop"))

    async def exercise():
        async with app.router.lifespan_context(app):
            assert calls == ["start"]
        assert calls == ["start", "stop"]

    import asyncio
    asyncio.run(exercise())


def test_cli_entrypoint_resolves_canonical_worker_supervisor():
    import main_fastapi

    assert main_fastapi.main is state.main



def test_asgi_lifespan_does_not_stop_workers_owned_elsewhere(monkeypatch):
    calls = []
    monkeypatch.setattr(state, "start_background_services", lambda: False)
    monkeypatch.setattr(state, "stop_background_services", lambda: calls.append("stop"))

    async def exercise():
        async with app.router.lifespan_context(app):
            assert calls == []
        assert calls == []

    import asyncio
    asyncio.run(exercise())
