"""Compatibility and ownership tests for the canonical versioned API routers."""
import ast
from importlib import import_module
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

ROUTER_MODULES = [
    "backtest", "client", "em", "favorites_backtest", "manual_paper",
    "ops", "paper_methods", "paper_reports", "paper_watchlist", "quotes",
    "strategy_sets", "strength_scan", "trade",
]


def test_legacy_router_imports_reexport_the_canonical_api_routers():
    for name in ROUTER_MODULES:
        canonical = import_module(f"api.v1.routers.{name}")
        compatibility = import_module(f"server.routers.{name}")
        assert compatibility is canonical, name


def test_legacy_auth_import_reexports_the_canonical_auth_adapter():
    canonical = import_module("api.auth.auth")
    compatibility = import_module("server.auth")
    assert compatibility is canonical
    assert compatibility.current_token is canonical.current_token
    assert compatibility.set_auth_cookie is canonical.set_auth_cookie
    assert compatibility._auth_token == canonical._auth_token


def test_strategy_v2_legacy_router_import_reexports_canonical_api_router():
    canonical = import_module("api.v1.routers.strategy_v2")
    compatibility = import_module("backend.strategy_v2.api.router")
    assert compatibility is canonical


def test_legacy_response_helper_reexports_canonical_api_response():
    canonical = import_module("api.responses")
    compatibility = import_module("server.responses")
    assert compatibility is canonical
    assert compatibility.err is canonical.err


def test_legacy_request_helpers_reexport_canonical_v1_helpers():
    canonical = import_module("api.v1.helpers")
    compatibility = import_module("server.helpers")
    assert compatibility is canonical
    assert compatibility.code_error is canonical.code_error
    assert compatibility._CODE_RE is canonical._CODE_RE


def test_auth_secret_default_path_remains_at_repository_root():
    canonical = import_module("api.auth.auth")
    assert Path(canonical.__file__).resolve().parents[3] == PROJECT_ROOT


def test_backend_server_package_contains_only_compatibility_facades():
    server_root = PROJECT_ROOT / "backend" / "server"
    source_files = list(server_root.glob("*.py")) + list((server_root / "routers").glob("*.py"))
    for source in source_files:
        tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
        business_definitions = [
            node for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        ]
        assert not business_definitions, f"legacy module still owns implementation: {source}"
