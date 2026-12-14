"""Compatibility module alias for :mod:`api.v1.routers.strategy_v2`."""
import sys
from api.v1.routers import strategy_v2 as _implementation

sys.modules[__name__] = _implementation
