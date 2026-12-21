"""Build one point-in-time 5m Paper context using the shared V1/V2 MTF feature path.

The builder intentionally does not synthesize a candidate universe. Until a
same-market-snapshot full-universe provider is supplied, DecisionRuntime keeps
new entries blocked while existing-position risk exits can use this context.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Mapping, Any

from backend.strategy_v2.application.decision_runtime import DecisionContext
from backend.strategy_v2.infrastructure.v1_backtest_context_builder import (
    V1BacktestContextBuilder,
    V1ContextContractError,
)


@dataclass(frozen=True, slots=True)
class BuiltPaperContext:
    context: DecisionContext
    provenance: Mapping[str, Any]


class V1PaperContextBuilder:
    """Construct exactly one completed 5m Paper context for an explicit as_of Bar."""

    def __init__(
        self,
        market_database_path: str = "data_cache/store.db",
        *,
        context_builder: V1BacktestContextBuilder | None = None,
    ) -> None:
        self._shared_builder = context_builder or V1BacktestContextBuilder(
            market_database_path,
        )

    def build(
        self,
        *,
        bond_code: str,
        bar_timestamp: datetime,
        run_id: str,
        snapshot_id: str,
        strategy_expressions: Mapping[str, Mapping[str, Any]],
        index_code: str | None = None,
    ) -> BuiltPaperContext:
        if not isinstance(bar_timestamp, datetime) or bar_timestamp.tzinfo is None:
            raise V1ContextContractError("paper_bar_timestamp_must_be_timezone_aware")
        if not bond_code.strip() or not run_id.strip() or not snapshot_id.strip():
            raise V1ContextContractError("paper_context_identity_missing")
        if set(strategy_expressions) != {"selection", "buy", "sell", "risk"}:
            raise V1ContextContractError("paper_context_requires_frozen_four_strategy_suite")

        built = self._shared_builder.build(
            bond_code=bond_code.strip(),
            timeframe="5m",
            start=bar_timestamp,
            end=bar_timestamp,
            run_id=run_id,
            snapshot_id=snapshot_id,
            index_code=index_code,
            strategy_expressions=strategy_expressions,
        )
        if len(built.contexts) != 1:
            raise V1ContextContractError(
                "paper_context_must_resolve_exactly_one_completed_5m_bar"
            )
        context = built.contexts[0]
        if context.bar_timestamp != bar_timestamp or context.as_of != bar_timestamp:
            raise V1ContextContractError("paper_context_bar_or_as_of_mismatch")
        if context.closed_bar is not True:
            raise V1ContextContractError("paper_context_requires_completed_signal_bar")
        metadata = context.features.get("__meta__", {})
        if not isinstance(metadata, Mapping) or metadata.get("closed_bar") is not True:
            raise V1ContextContractError("paper_context_feature_snapshot_not_closed")
        # Do not carry backtest execution mode into a realtime Paper decision.
        paper_context = replace(context, execution_mode="paper")
        provenance = {
            **dict(built.provenance),
            "execution_mode": "paper",
            "decision_bar_timestamp": bar_timestamp.isoformat(),
            "candidate_universe_status": "not_attached_fail_closed",
            "entry_authorized": False,
            "risk_exit_context_available": True,
        }
        return BuiltPaperContext(paper_context, provenance)
