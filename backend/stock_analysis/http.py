"""Compatibility alias for the shared market-data HTTP transport."""
import sys

from infrastructure.market_data import http_client as _implementation

sys.modules[__name__] = _implementation
