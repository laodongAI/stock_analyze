"""Compatibility alias for the canonical market-domain indicators."""
import sys

from domains.market import indicators as _implementation

sys.modules[__name__] = _implementation
