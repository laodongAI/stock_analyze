"""Compatibility alias for the Redis/cache infrastructure adapter."""
import sys

from infrastructure.cache import redis_cache as _implementation

sys.modules[__name__] = _implementation
