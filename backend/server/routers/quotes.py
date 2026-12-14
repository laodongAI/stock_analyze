"""Compatibility module alias for :mod:`api.v1.routers.quotes`."""
import sys
from api.v1.routers import quotes as _implementation

sys.modules[__name__] = _implementation
