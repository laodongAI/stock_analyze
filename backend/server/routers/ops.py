"""Compatibility module alias for :mod:`api.v1.routers.ops`."""
import sys
from api.v1.routers import ops as _implementation

sys.modules[__name__] = _implementation
