"""Application orchestration for completed-Bar Strategy V2 Paper decisions."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Mapping


@dataclass(frozen=True, slots=True)
class PaperDecisionOutcome:
    execution_result: Any
    context_provenance: Mapping[str, Any]
    candidate_snapshot_attached: bool


class PaperDecisionService:
    """Build the shared MTF context, bind a same-snapshot universe, then execute.

    Candidate snapshots are optional only to preserve risk-only evaluation. If a
    candidate snapshot is absent, mismatched or not entry-authorized, no candidates
    are attached; StrategyRuntime's candidate-universe gate must block new exposure.
    """

    def __init__(
        self, *, context_builder: Any, paper_adapter: Any,
        candidate_snapshot_repository: Any | None = None,
    ) -> None:
        self.context_builder = context_builder
        self.paper_adapter = paper_adapter
        self.candidate_snapshot_repository = candidate_snapshot_repository

    def process_completed_bar(
        self,
        *,
        bond_code: str,
        bar_timestamp: datetime,
        completed_bar: Any,
        run_id: str,
        strategy_snapshot_id: str,
        market_snapshot_id: str,
        account_id: str,
        strategy_expressions: Mapping[str, Mapping[str, Any]],
        candidate_snapshot: Mapping[str, Any] | None = None,
        candidate_snapshot_id: str | None = None,
        participation_rate: float = 0.05,
        slippage_bps: float = 5.0,
        fee_rate: float = 0.0005,
        max_wait_bars: int = 3,
        lease_guard: Any | None = None,
        worker_fence: Mapping[str, Any] | None = None,
    ) -> PaperDecisionOutcome:
        if lease_guard is not None:
            lease_guard()
        if not market_snapshot_id or not strategy_snapshot_id or not account_id:
            raise ValueError("paper decision identity fields are required")
        if getattr(completed_bar, "is_closed", False) is not True:
            raise ValueError("Paper decisions require a completed 5m Bar")
        if getattr(completed_bar, "timestamp", None) != bar_timestamp:
            raise ValueError("completed execution Bar must match the decision Bar")
        built = self.context_builder.build(
            bond_code=bond_code,
            bar_timestamp=bar_timestamp,
            run_id=run_id,
            snapshot_id=strategy_snapshot_id,
            strategy_expressions=strategy_expressions,
        )
        context = built.context
        if context.execution_mode != "paper" or context.closed_bar is not True:
            raise ValueError("Paper context builder returned a non-Paper or open-Bar context")
        if candidate_snapshot is None and candidate_snapshot_id and self.candidate_snapshot_repository is not None:
            candidate_snapshot = self.candidate_snapshot_repository.load_candidate_snapshot(
                candidate_snapshot_id
            )
        candidates = ()
        attached_snapshot_id = None
        attached = False
        if isinstance(candidate_snapshot, Mapping):
            same_market = candidate_snapshot.get("market_snapshot_id") == market_snapshot_id
            same_as_of = candidate_snapshot.get("as_of") == bar_timestamp.isoformat()
            snapshot_id = candidate_snapshot.get("candidate_universe_snapshot_id")
            rows = candidate_snapshot.get("candidates")
            if same_market and same_as_of and snapshot_id and isinstance(rows, list):
                if candidate_snapshot.get("entry_authorized") is True:
                    candidates = tuple(rows)
                    attached_snapshot_id = str(snapshot_id)
                    attached = True
        features = dict(context.features)
        meta = dict(features.get("__meta__") or {})
        meta.update({
            "market_snapshot_id": market_snapshot_id,
            "candidate_universe_snapshot_id": attached_snapshot_id,
            "candidate_universe_attached": attached,
        })
        features["__meta__"] = meta
        context = replace(
            context,
            market_snapshot_id=market_snapshot_id,
            candidate_universe=candidates,
            candidate_universe_snapshot_id=attached_snapshot_id,
            features=features,
        )
        if lease_guard is not None:
            # The worker fencing token is checked immediately before entering the
            # adapter. The adapter must still enforce the execution idempotency key
            # in its ledger transaction to close the lease-expiry race.
            lease_guard()
        result = self.paper_adapter.process_completed_bar(
            context,
            account_id=account_id,
            completed_bar=completed_bar,
            participation_rate=participation_rate,
            slippage_bps=slippage_bps,
            fee_rate=fee_rate,
            max_wait_bars=max_wait_bars,
            worker_fence=worker_fence,
        )
        return PaperDecisionOutcome(
            execution_result=result,
            context_provenance={
                **dict(built.provenance),
                "market_snapshot_id": market_snapshot_id,
                "candidate_universe_snapshot_id": attached_snapshot_id,
                "candidate_universe_attached": attached,
                "new_entry_fail_closed": not attached,
            },
            candidate_snapshot_attached=attached,
        )


__all__ = ["PaperDecisionOutcome", "PaperDecisionService"]
