"""Compatibility alias for the canonical V1 strategy-set rules domain module.

The implementation is pure calculation code and lives in domains.strategy.
"""
import sys

from domains.strategy import legacy_strategy_set_rules as _implementation

sys.modules[__name__] = _implementation
