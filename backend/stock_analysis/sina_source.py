"""Compatibility alias for the Sina market-data provider adapter."""
import sys

from infrastructure.market_data.providers import sina as _implementation

sys.modules[__name__] = _implementation
