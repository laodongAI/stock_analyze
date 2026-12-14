"""Compatibility module alias for the canonical :mod:`api.responses` implementation."""
import sys
from api import responses as _implementation

sys.modules[__name__] = _implementation
