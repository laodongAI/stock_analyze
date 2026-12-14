"""Compatibility facade; canonical implementation is :mod:`api.v1.routers.strength_scan`."""
from api.v1.routers import strength_scan as _implementation

bp = _implementation.bp
__all__ = [name for name in dir(_implementation) if not name.startswith("__")]


def __getattr__(name: str):
    return getattr(_implementation, name)


def __dir__():
    return sorted(set(globals()) | set(dir(_implementation)))
