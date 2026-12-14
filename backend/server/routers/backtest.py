"""Compatibility module alias for :mod:`api.v1.routers.backtest`."""
import sys
from api.v1.routers import backtest as _implementation

sys.modules[__name__] = _implementation
