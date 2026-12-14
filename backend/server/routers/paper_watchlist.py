"""Compatibility module alias for :mod:`api.v1.routers.paper_watchlist`."""
import sys
from api.v1.routers import paper_watchlist as _implementation

sys.modules[__name__] = _implementation
