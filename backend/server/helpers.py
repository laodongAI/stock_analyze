"""Compatibility module alias for the canonical :mod:`api.v1.helpers` implementation."""
import sys
from api.v1 import helpers as _implementation

sys.modules[__name__] = _implementation
