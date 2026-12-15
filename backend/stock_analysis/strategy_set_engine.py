"""Compatibility alias for the V1 strategy-set Application execution service."""
import sys

from application.services import legacy_strategy_set_engine as _implementation

sys.modules[__name__] = _implementation
