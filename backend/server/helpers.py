"""Compatibility facade for the canonical :mod:`api.v1.helpers` module."""
from api.v1 import helpers as _implementation

__all__ = [name for name in dir(_implementation) if not name.startswith("__")]


def __getattr__(name: str):
    return getattr(_implementation, name)


def __dir__():
    return sorted(set(globals()) | set(dir(_implementation)))
