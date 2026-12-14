"""Compatibility alias for shared SQLite schema transaction helpers."""
import sys
from infrastructure.persistence.sqlite import transactions as _implementation

sys.modules[__name__] = _implementation
