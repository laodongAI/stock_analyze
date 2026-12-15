"""Compatibility package: legacy server imports resolve to backend/server."""
from pathlib import Path as _Path
import sys as _sys

_BACKEND_ROOT = _Path(__file__).resolve().parents[1] / "backend"
_BACKEND_PACKAGE = _BACKEND_ROOT / "server"
if not (_BACKEND_PACKAGE / "__init__.py").is_file():
    raise ImportError(f"canonical backend server package is missing: {_BACKEND_PACKAGE}")
if str(_BACKEND_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_BACKEND_ROOT))

# Preserve the historical import name while making backend/server the only
# source directory. The backend root is also required for app/api imports.
__path__ = [str(_BACKEND_PACKAGE)]
__file__ = str(_BACKEND_PACKAGE / "__init__.py")
