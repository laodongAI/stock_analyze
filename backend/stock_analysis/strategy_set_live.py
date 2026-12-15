"""Compatibility facade for the Application-owned strategy-set live engine.

Legacy tests and callers may still construct the engine without explicit ports;
that compatibility wiring lives here, while the Application engine itself
requires all ports to be supplied by the Composition Root.
"""
from typing import Any

from application.services.strategy_set_live_engine import (
    RuleSetLiveEngine as _ApplicationRuleSetLiveEngine,
    DECISION_DELAY_SECONDS, POOL_CANDIDATES, PAPER_SOURCE,
)
from app.strategy_set_live_composition import live_engine


class RuleSetLiveEngine(_ApplicationRuleSetLiveEngine):
    def __init__(self, market: Any = None, interval_seconds: int = 15,
                 decision_delay_seconds: int = DECISION_DELAY_SECONDS,
                 ledger: Any = None, calendar: Any = None):
        from infrastructure.legacy.strategy_set_live_ledger import LegacyStrategySetLiveLedger
        from infrastructure.legacy.strategy_set_live_market import LegacyStrategySetLiveMarket
        from infrastructure.legacy.strategy_set_read_repository import LegacyStrategySetCalendar
        from stock_analysis import store, strategy_set_store

        super().__init__(
            market=market or LegacyStrategySetLiveMarket(),
            interval_seconds=interval_seconds,
            decision_delay_seconds=decision_delay_seconds,
            ledger=ledger or LegacyStrategySetLiveLedger(strategy_set_store),
            calendar=calendar or LegacyStrategySetCalendar(store),
        )


__all__ = [
    "RuleSetLiveEngine", "live_engine", "DECISION_DELAY_SECONDS",
    "POOL_CANDIDATES", "PAPER_SOURCE",
]
