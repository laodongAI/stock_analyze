"""Compatibility facade; lifecycle implementation lives in :mod:`app.worker_supervisor`."""
from app import worker_supervisor as _implementation

__all__ = [name for name in dir(_implementation) if not name.startswith("__")]


def __getattr__(name: str):
    return getattr(_implementation, name)


def __dir__():
    return sorted(set(globals()) | set(dir(_implementation)))
