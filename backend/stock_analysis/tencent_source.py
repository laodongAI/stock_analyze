"""Compatibility alias for the Tencent market-data provider adapter."""
import sys

from infrastructure.market_data.providers import tencent as _implementation

sys.modules[__name__] = _implementation
