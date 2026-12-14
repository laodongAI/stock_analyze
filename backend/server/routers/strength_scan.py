"""Compatibility module alias for :mod:`api.v1.routers.strength_scan`."""
import sys
from api.v1.routers import strength_scan as _implementation

sys.modules[__name__] = _implementation
