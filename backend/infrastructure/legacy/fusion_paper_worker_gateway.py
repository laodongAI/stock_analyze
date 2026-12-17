"""Infrastructure adapter for legacy market, strategy and paper-ledger dependencies."""
from __future__ import annotations

from typing import Any


class LegacyFusionPaperWorkerGateway:
    """Expose legacy V1 infrastructure ports to Application worker use cases.

    SQL and ledger behavior are implemented by the Infrastructure ledger repository;
    this adapter is the only place where the worker service resolves those modules.
    """

    def __init__(self, ledger_repository: Any | None = None) -> None:
        from stock_analysis import (
            bonds, data, paper_methods, paper_strategy_runtime,
            paper_watchlist, paper_execution, store, strategy_fusion,
        )
        from stock_analysis import fusion_paper_engine
        from infrastructure.repositories.fusion_paper_ledger import FusionPaperLedgerRepository
        from stock_analysis.config import BOND_COST
        from stock_analysis.log import get_logger

        self.bonds = bonds
        self.fusion_live = ledger_repository or FusionPaperLedgerRepository()
        self.paper_methods = paper_methods
        self.paper_strategy_runtime = paper_strategy_runtime
        self.paper_watchlist = paper_watchlist
        self.paper_execution = paper_execution
        self.get_fusion_strategy = store.get_fusion_strategy
        self.strategy_fusion = strategy_fusion
        self.logger = get_logger("fusion_paper_engine")
        self.growth_index_market_gate = fusion_paper_engine.growth_index_market_gate
        self.get_paper_preflight = fusion_paper_engine.get_paper_preflight
        self.evaluate_paper_strategy = paper_strategy_runtime.evaluate_paper_strategy
        self.target_position_ratio = paper_strategy_runtime.target_position_ratio
        self.fetch_stock_kline = data.fetch_stock_kline
        self.BOND_COST = BOND_COST
        self.calculate_bar_fill = paper_execution.calculate_bar_fill
        self.validate_bond_price_band = paper_execution.validate_bond_price_band
        self.validate_next_completed_bar = paper_execution.validate_next_completed_bar


__all__ = ["LegacyFusionPaperWorkerGateway"]
