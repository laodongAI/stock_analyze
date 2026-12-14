"""Compatibility module alias for the canonical :mod:`app.worker_supervisor` implementation."""
import sys
from app import worker_supervisor as _implementation

sys.modules[__name__] = _implementation
