from pathlib import Path

import server
import stock_analysis
from stock_analysis import data, log, singleton, source_guard, store

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND_ROOT = PROJECT_ROOT / "backend"


def test_legacy_packages_resolve_from_backend_source_root():
    assert Path(server.__file__).resolve().parent == BACKEND_ROOT / "server"
    assert Path(stock_analysis.__file__).resolve().parent == BACKEND_ROOT / "stock_analysis"


def test_runtime_data_paths_remain_at_repository_root():
    expected_cache = PROJECT_ROOT / "data_cache"
    assert Path(data.CACHE_DIR).resolve() == expected_cache
    assert Path(store.CACHE_DIR).resolve() == expected_cache
    assert Path(singleton.CACHE_DIR).resolve() == expected_cache
    assert Path(source_guard.CACHE_DIR).resolve() == expected_cache
    assert Path(log.LOG_DIR).resolve() == expected_cache / "logs"


def test_root_legacy_packages_redirect_submodules_to_backend():
    """A clean checkout-root import must resolve only canonical backend modules."""
    import json
    import os
    import subprocess
    import sys

    code = """
import importlib.util
import json
import sys
import server
import stock_analysis
import server.app
import stock_analysis.store
print(json.dumps({
    "server_file": server.__file__,
    "server_path": list(server.__path__),
    "stock_file": stock_analysis.__file__,
    "stock_path": list(stock_analysis.__path__),
    "backend_root_on_path": str((__import__("pathlib").Path.cwd() / "backend").resolve()) in [str(__import__("pathlib").Path(p).resolve()) for p in sys.path if p],
    "server_app": importlib.util.find_spec("server.app").origin,
    "stock_store": importlib.util.find_spec("stock_analysis.store").origin,
}))
"""
    env = os.environ.copy()
    # A clean interpreter must receive the canonical backend package root explicitly;
    # the repository root no longer contains compatibility package shims.
    env["PYTHONPATH"] = str(BACKEND_ROOT)
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    payload = json.loads(result.stdout)
    assert Path(payload["server_file"]).resolve() == BACKEND_ROOT / "server" / "__init__.py"
    assert Path(payload["stock_file"]).resolve() == BACKEND_ROOT / "stock_analysis" / "__init__.py"
    assert payload["backend_root_on_path"] is True
    assert Path(payload["server_app"]).resolve() == BACKEND_ROOT / "server" / "app.py"
    assert Path(payload["stock_store"]).resolve() == BACKEND_ROOT / "stock_analysis" / "store.py"
    assert [Path(item).resolve() for item in payload["server_path"]] == [BACKEND_ROOT / "server"]
    assert [Path(item).resolve() for item in payload["stock_path"]] == [BACKEND_ROOT / "stock_analysis"]



def test_root_level_compatibility_packages_are_removed():
    from pathlib import Path

    project_root = Path(__file__).resolve().parents[1]
    backend_root = project_root / "backend"
    assert not (project_root / "server").exists()
    assert not (project_root / "stock_analysis").exists()

    import importlib.util

    for package in ("server", "stock_analysis"):
        spec = importlib.util.find_spec(package)
        assert spec is not None and spec.origin
        assert Path(spec.origin).resolve() == (
            backend_root / package / "__init__.py"
        ).resolve()


def test_fastapi_entrypoint_uses_canonical_worker_supervisor():
    import ast
    from pathlib import Path

    project_root = Path(__file__).resolve().parents[1]
    tree = ast.parse((project_root / "main_fastapi.py").read_text(encoding="utf-8"))
    imports = {
        (node.module, alias.name)
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    assert ("app.worker_supervisor", "main") in imports
    assert ("server.state", "main") not in imports
