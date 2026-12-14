"""Compatibility module alias for :mod:`api.v1.routers.strategy_sets`."""
import sys
from api.v1.routers import strategy_sets as _implementation

sys.modules[__name__] = _implementation
