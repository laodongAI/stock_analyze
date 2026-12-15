"""Infrastructure factory isolating legacy V1 adapters used by the live paper engine."""
from __future__ import annotations

from application.services.strategy_set_live_engine import RuleSetLiveEngine
from infrastructure.legacy.strategy_set_live_ledger import LegacyStrategySetLiveLedger
from infrastructure.legacy.strategy_set_live_market import LegacyStrategySetLiveMarket
from infrastructure.legacy.strategy_set_read_repository import LegacyStrategySetCalendar


def build_legacy_strategy_set_live_engine() -> RuleSetLiveEngine:
    # The two historical modules are deliberately confined to this adapter factory.
    from stock_analysis import store, strategy_set_store

    return RuleSetLiveEngine(
        market=LegacyStrategySetLiveMarket(),
        ledger=LegacyStrategySetLiveLedger(strategy_set_store),
        calendar=LegacyStrategySetCalendar(store),
    )


__all__ = ["build_legacy_strategy_set_live_engine"]
