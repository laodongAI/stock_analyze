"""Compatibility module alias for :mod:`api.v1.routers.paper_methods`."""
import sys
from api.v1.routers import paper_methods as _implementation

sys.modules[__name__] = _implementation
