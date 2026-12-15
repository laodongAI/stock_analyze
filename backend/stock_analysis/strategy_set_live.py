"""Compatibility facade for the Application-owned strategy-set live engine."""
from application.services.strategy_set_live_engine import (
    RuleSetLiveEngine, DECISION_DELAY_SECONDS, POOL_CANDIDATES, PAPER_SOURCE,
)
from app.strategy_set_live_composition import live_engine

__all__ = [
    "RuleSetLiveEngine", "live_engine", "DECISION_DELAY_SECONDS",
    "POOL_CANDIDATES", "PAPER_SOURCE",
]
