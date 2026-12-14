"""Compatibility import for the canonical application composition package.

New application wiring lives in :mod:`app.main`. Keep this module until all
legacy launchers and tests have migrated to the new import path.
"""
from app.main import app
from app.settings import BACKEND_ROOT, DATA_DIR, DIST_DIR, PROJECT_ROOT, RESULTS_DIR

__all__ = [
    "app", "BACKEND_ROOT", "DATA_DIR", "DIST_DIR", "PROJECT_ROOT", "RESULTS_DIR",
]
