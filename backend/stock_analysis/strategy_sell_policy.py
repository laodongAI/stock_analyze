"""Compatibility alias for the strategy-domain staged sell policy."""
import sys

from domains.strategy import sell_policy as _implementation

sys.modules[__name__] = _implementation
