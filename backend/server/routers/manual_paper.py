"""Compatibility module alias for :mod:`api.v1.routers.manual_paper`."""
import sys
from api.v1.routers import manual_paper as _implementation

sys.modules[__name__] = _implementation
