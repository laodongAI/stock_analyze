"""Compatibility facade; canonical implementation is :mod:`api.v1.routers.manual_paper`."""
from api.v1.routers import manual_paper as _implementation

bp = _implementation.bp
__all__ = [name for name in dir(_implementation) if not name.startswith("__")]


def __getattr__(name: str):
    return getattr(_implementation, name)


def __dir__():
    return sorted(set(globals()) | set(dir(_implementation)))
