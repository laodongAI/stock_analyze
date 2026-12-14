"""Compatibility alias for convertible-bond domain trading rules."""
import sys

from domains.bonds import trading_rules as _implementation

sys.modules[__name__] = _implementation
