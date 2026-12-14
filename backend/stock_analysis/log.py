"""Compatibility alias for canonical logging infrastructure."""
import sys

from infrastructure.observability import logging as _implementation

sys.modules[__name__] = _implementation
