"""Compatibility module alias for :mod:`api.v1.routers.em`."""
import sys
from api.v1.routers import em as _implementation

sys.modules[__name__] = _implementation
