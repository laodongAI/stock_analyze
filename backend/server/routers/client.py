"""Compatibility module alias for :mod:`api.v1.routers.client`."""
import sys
from api.v1.routers import client as _implementation

sys.modules[__name__] = _implementation
