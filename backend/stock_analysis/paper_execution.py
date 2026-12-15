"""Compatibility alias for pure strategy-domain paper execution rules."""
import sys

from domains.strategy import paper_execution as _implementation

sys.modules[__name__] = _implementation
