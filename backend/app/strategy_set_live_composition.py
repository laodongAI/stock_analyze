"""Composition root for the V1 strategy-set live paper engine."""
from __future__ import annotations

from application.services.strategy_set_live_engine import RuleSetLiveEngine
from infrastructure.legacy.strategy_set_live_ledger import LegacyStrategySetLiveLedger
from infrastructure.legacy.strategy_set_read_repository import LegacyStrategySetCalendar
from stock_analysis import store, strategy_set_store
from stock_analysis.strategy_set_data import LiveMarket

live_engine = RuleSetLiveEngine(
    market=LiveMarket(),
    ledger=LegacyStrategySetLiveLedger(strategy_set_store),
    calendar=LegacyStrategySetCalendar(store),
)

__all__ = ["live_engine", "RuleSetLiveEngine"]
