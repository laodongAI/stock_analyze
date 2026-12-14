"""Compatibility alias for the strategy-domain intraday decision rules."""
import sys

from domains.strategy import intraday_rules as _implementation

sys.modules[__name__] = _implementation
