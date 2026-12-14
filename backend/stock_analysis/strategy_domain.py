"""Compatibility alias for the V1 strategy-domain model contract."""
import sys

from domains.strategy import legacy_models as _implementation

sys.modules[__name__] = _implementation
