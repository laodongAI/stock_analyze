"""Compatibility alias for canonical local secret-protection infrastructure."""
import sys

from infrastructure.security import secrets as _implementation

sys.modules[__name__] = _implementation
