"""Compatibility package: legacy server imports resolve to backend/server."""
from pathlib import Path as _Path

_BACKEND_PACKAGE = _Path(__file__).resolve().parents[1] / "backend" / "server"
if not (_BACKEND_PACKAGE / "__init__.py").is_file():
    raise ImportError(f"canonical backend server package is missing: {_BACKEND_PACKAGE}")

# Preserve the historical import name while making backend/server the only
# source directory. Submodules (including router facades) load from this path.
__path__ = [str(_BACKEND_PACKAGE)]
__file__ = str(_BACKEND_PACKAGE / "__init__.py")
