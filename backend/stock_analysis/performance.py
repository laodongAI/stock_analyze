"""Compatibility alias for canonical performance observability."""
import sys

from infrastructure.observability import performance as _implementation

sys.modules[__name__] = _implementation
