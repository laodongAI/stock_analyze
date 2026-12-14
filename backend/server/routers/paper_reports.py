"""Compatibility module alias for :mod:`api.v1.routers.paper_reports`."""
import sys
from api.v1.routers import paper_reports as _implementation

sys.modules[__name__] = _implementation
