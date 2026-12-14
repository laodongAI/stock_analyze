"""Compatibility alias for the V1 strategy-set persistence repository."""
import sys

from infrastructure.persistence.repositories import v1_strategy_set_store as _implementation

sys.modules[__name__] = _implementation
