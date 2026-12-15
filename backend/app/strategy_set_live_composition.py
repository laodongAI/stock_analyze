"""Composition root for the V1 strategy-set live paper engine."""
from __future__ import annotations

from application.services.strategy_set_live_engine import RuleSetLiveEngine
from infrastructure.legacy.strategy_set_live_ledger import LegacyStrategySetLiveLedger
from infrastructure.legacy.strategy_set_live_market import LegacyStrategySetLiveMarket
from infrastructure.legacy.strategy_set_read_repository import LegacyStrategySetCalendar
from stock_analysis import store, strategy_set_store

live_engine = RuleSetLiveEngine(
    market=LegacyStrategySetLiveMarket(),
    ledger=LegacyStrategySetLiveLedger(strategy_set_store),
    calendar=LegacyStrategySetCalendar(store),
)

__all__ = ["live_engine", "RuleSetLiveEngine"]
