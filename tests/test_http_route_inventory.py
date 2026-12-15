"""Static parity checks for the committed HTTP route inventory."""
import ast
import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
INVENTORY_PATH = PROJECT_ROOT / "backend" / "inventory" / "http_routes.json"


def _router_prefix(tree: ast.Module) -> str:
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == "APIRouter":
            for keyword in node.keywords:
                if keyword.arg == "prefix" and isinstance(keyword.value, ast.Constant):
                    return str(keyword.value.value)
    return ""


def _declared_routes(source_path: Path) -> set[tuple[str, str]]:
    tree = ast.parse(source_path.read_text(encoding="utf-8"), filename=str(source_path))
    prefix = _router_prefix(tree)
    routes = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
                continue
            method = decorator.func.attr.upper()
            if method not in {"GET", "POST", "PUT", "PATCH", "DELETE", "WEBSOCKET"}:
                continue
            if not decorator.args or not isinstance(decorator.args[0], ast.Constant):
                continue
            path = decorator.args[0].value
            if isinstance(path, str):
                routes.add((method, prefix + path))
    return routes


def test_http_route_inventory_matches_source_decorators():
    inventory = json.loads(INVENTORY_PATH.read_text(encoding="utf-8"))
    declared = set()
    for router in inventory["routers"]:
        source = PROJECT_ROOT / router["file"]
        routes = _declared_routes(source)
        listed = {(item["method"], item["path"]) for item in router["routes"]}
        assert routes == listed, f"route inventory drift in {router['file']}"
        assert len(listed) == router["route_count"]
        assert not declared.intersection(listed), f"duplicate HTTP route in {router['file']}"
        declared.update(listed)
    assert len(declared) == inventory["total_routes"] == 322


def test_legacy_router_imports_are_identity_aliases_of_canonical_modules():
    """Legacy import paths must expose the exact canonical router implementation."""
    import importlib

    router_names = (
        "backtest", "client", "em", "favorites_backtest", "manual_paper",
        "ops", "paper_methods", "paper_reports", "paper_watchlist", "quotes",
        "strategy_sets", "strength_scan", "trade",
    )
    for name in router_names:
        legacy = importlib.import_module(f"server.routers.{name}")
        canonical = importlib.import_module(f"api.v1.routers.{name}")
        assert legacy is canonical, f"legacy router alias diverged: {name}"

    legacy_v2 = importlib.import_module("strategy_v2.api.router")
    canonical_v2 = importlib.import_module("api.v1.routers.strategy_v2")
    assert legacy_v2 is canonical_v2
