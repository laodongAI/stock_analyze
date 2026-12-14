"""Compatibility alias for the bond lifecycle application query."""
import sys

from application.queries import bond_lifecycle as _implementation

sys.modules[__name__] = _implementation
