"""Compatibility alias for the market-data source circuit breaker."""
import sys

from infrastructure.market_data import source_guard as _implementation

sys.modules[__name__] = _implementation
