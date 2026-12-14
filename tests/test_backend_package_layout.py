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
