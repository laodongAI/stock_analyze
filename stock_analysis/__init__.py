"""Compatibility package: legacy stock_analysis imports resolve to backend/stock_analysis."""
from pathlib import Path as _Path

_BACKEND_PACKAGE = _Path(__file__).resolve().parents[1] / "backend" / "stock_analysis"
if not (_BACKEND_PACKAGE / "__init__.py").is_file():
    raise ImportError(f"canonical backend stock_analysis package is missing: {_BACKEND_PACKAGE}")

# Keep old import paths working while ensuring there is only one implementation.
__path__ = [str(_BACKEND_PACKAGE)]
__file__ = str(_BACKEND_PACKAGE / "__init__.py")
