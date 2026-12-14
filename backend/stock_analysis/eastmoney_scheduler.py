"""Compatibility alias for the canonical EastMoney infrastructure scheduler."""
import sys

from infrastructure.scheduler import eastmoney as _implementation

sys.modules[__name__] = _implementation
