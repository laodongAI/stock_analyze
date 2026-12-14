"""Compatibility module alias for the canonical :mod:`api.auth.auth` implementation."""
import sys
from api.auth import auth as _implementation

sys.modules[__name__] = _implementation
