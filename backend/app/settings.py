"""Filesystem settings for the application composition layer."""
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = PROJECT_ROOT / "backend"
DIST_DIR = BACKEND_ROOT / "server" / "dist"
DATA_DIR = PROJECT_ROOT / "data_cache"
RESULTS_DIR = PROJECT_ROOT / "results"
