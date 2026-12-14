"""Compatibility alias for the canonical market indicator cache adapter."""
import sys

from infrastructure.cache import indicator_cache as _implementation

sys.modules[__name__] = _implementation
