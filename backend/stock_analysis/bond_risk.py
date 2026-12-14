"""Compatibility alias for convertible-bond domain risk rules."""
import sys

from domains.bonds import risk as _implementation

sys.modules[__name__] = _implementation
