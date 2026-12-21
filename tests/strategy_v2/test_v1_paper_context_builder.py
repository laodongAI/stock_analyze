from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

import pytest

from backend.strategy_v2.application.decision_runtime import DecisionContext
from backend.strategy_v2.infrastructure.v1_paper_context_builder import (
    V1PaperContextBuilder,
)
from backend.strategy_v2.infrastructure.v1_backtest_context_builder import (
    V1ContextContractError,
)


@dataclass
class _Built:
    contexts: tuple[DecisionContext, ...]
    provenance: dict


class _SharedBuilder:
    def __init__(self, contexts):
        self.contexts = contexts
        self.calls = []

    def build(self, **kwargs):
        self.calls.append(kwargs)
        return _Built(self.contexts, {"point_in_time": True})


def _context(stamp: datetime) -> DecisionContext:
    return DecisionContext(
        run_id="run-1",
        snapshot_id="snapshot-1",
        symbol="123001",
        timeframe="5m",
        as_of=stamp,
        bar_timestamp=stamp,
        closed_bar=True,
        features={"bond_price": 100.0, "__meta__": {"closed_bar": True}},
        execution_mode="backtest",
    )


def _suite():
    return {kind: {"op": "literal", "value": True}
            for kind in ("selection", "buy", "sell", "risk")}


def test_paper_context_builder_reuses_shared_mtf_path_and_sets_paper_mode():
    stamp = datetime(2026, 12, 21, 2, 0, tzinfo=timezone.utc)
    shared = _SharedBuilder((_context(stamp),))
    builder = V1PaperContextBuilder(context_builder=shared)

    built = builder.build(
        bond_code="123001",
        bar_timestamp=stamp,
        run_id="run-1",
        snapshot_id="snapshot-1",
        strategy_expressions=_suite(),
    )

    assert built.context.execution_mode == "paper"
    assert built.context.closed_bar is True
    assert built.context.bar_timestamp == stamp
    assert shared.calls[0]["timeframe"] == "5m"
    assert shared.calls[0]["start"] == stamp
    assert shared.calls[0]["end"] == stamp
    assert built.provenance["candidate_universe_status"] == "not_attached_fail_closed"
    assert built.provenance["entry_authorized"] is False


def test_paper_context_builder_rejects_missing_or_multiple_decision_bars():
    stamp = datetime(2026, 12, 21, 2, 0, tzinfo=timezone.utc)
    shared = _SharedBuilder(())
    builder = V1PaperContextBuilder(context_builder=shared)
    with pytest.raises(V1ContextContractError, match="exactly_one"):
        builder.build(
            bond_code="123001",
            bar_timestamp=stamp,
            run_id="run-1",
            snapshot_id="snapshot-1",
            strategy_expressions=_suite(),
        )
