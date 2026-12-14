"""Compatibility alias for the application-wide Unit of Work contract."""
import sys

from application.ports import unit_of_work as _implementation

sys.modules[__name__] = _implementation
