"""Compatibility package: legacy stock_analysis imports resolve to backend/stock_analysis."""
from pathlib import Path as _Path
import sys as _sys

_BACKEND_ROOT = _Path(__file__).resolve().parents[1] / "backend"
_BACKEND_PACKAGE = _BACKEND_ROOT / "stock_analysis"
if not (_BACKEND_PACKAGE / "__init__.py").is_file():
    raise ImportError(f"canonical backend stock_analysis package is missing: {_BACKEND_PACKAGE}")
if str(_BACKEND_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_BACKEND_ROOT))

# Keep old import paths working while ensuring there is only one implementation.
__path__ = [str(_BACKEND_PACKAGE)]
__file__ = str(_BACKEND_PACKAGE / "__init__.py")
