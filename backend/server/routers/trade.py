"""Compatibility module alias for :mod:`api.v1.routers.trade`."""
import sys
from api.v1.routers import trade as _implementation

sys.modules[__name__] = _implementation
