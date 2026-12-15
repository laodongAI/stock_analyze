"""Compatibility import for the canonical application composition package.

New application wiring lives in :mod:`app.main`. Keep this module until all
legacy launchers and tests have migrated to the new import path.
"""
from app.main import app
from app.settings import BACKEND_ROOT, DATA_DIR, DIST_DIR as _DIST_DIR, PROJECT_ROOT, RESULTS_DIR
from app.worker_supervisor import STARTED_AT, engine, start_background_services, stop_background_services

BASE_DIR = str(PROJECT_ROOT)
DIST_DIR = str(_DIST_DIR)

__all__ = [
    "app", "BASE_DIR", "BACKEND_ROOT", "DATA_DIR", "DIST_DIR",
    "PROJECT_ROOT", "RESULTS_DIR", "STARTED_AT", "engine",
    "start_background_services", "stop_background_services",
]
