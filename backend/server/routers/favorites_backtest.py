"""Compatibility module alias for :mod:`api.v1.routers.favorites_backtest`."""
import sys
from api.v1.routers import favorites_backtest as _implementation

sys.modules[__name__] = _implementation
