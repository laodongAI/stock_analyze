"""Compatibility alias for the V1 strategy-set Application review service."""
import sys

from application.services import legacy_strategy_set_review as _implementation

sys.modules[__name__] = _implementation
