"""Composition root for the V1 strategy-set live paper engine."""
from __future__ import annotations

from infrastructure.legacy.strategy_set_live_factory import (
    build_legacy_strategy_set_live_engine,
)

live_engine = build_legacy_strategy_set_live_engine()

__all__ = ["live_engine"]
