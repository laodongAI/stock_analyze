from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from backend.strategy_v2.application.decision_runtime import DecisionContext
from backend.strategy_v2.application.paper_decision_service import PaperDecisionService


STAMP = datetime(2026, 12, 21, 2, 0, tzinfo=timezone.utc)


class _Builder:
    def build(self, **kwargs):
        context = DecisionContext(
            run_id=kwargs["run_id"], snapshot_id=kwargs["snapshot_id"],
            symbol=kwargs["bond_code"], timeframe="5m", as_of=STAMP,
            bar_timestamp=STAMP, closed_bar=True,
            features={"bond_price": 100, "__meta__": {"closed_bar": True}},
            execution_mode="paper",
        )
        return SimpleNamespace(context=context, provenance={"closed_bar": True})


class _Adapter:
    def __init__(self):
        self.context = None
        self.kwargs = None

    def process_completed_bar(self, context, **kwargs):
        self.context = context
        self.kwargs = kwargs
        return {"status": "processed"}


def _service():
    adapter = _Adapter()
    return PaperDecisionService(context_builder=_Builder(), paper_adapter=adapter), adapter


def _call(service, candidate_snapshot=None):
    return service.process_completed_bar(
        bond_code="123001", bar_timestamp=STAMP,
        completed_bar=SimpleNamespace(timestamp=STAMP, is_closed=True),
        run_id="paper-run", strategy_snapshot_id="suite-snapshot",
        market_snapshot_id="market-snapshot", account_id="paper-account",
        strategy_expressions={key: {"type": "literal", "value": True}
                              for key in ("selection", "buy", "sell", "risk")},
        candidate_snapshot=candidate_snapshot,
    )


def test_paper_service_fails_closed_without_same_snapshot_candidate_universe():
    service, adapter = _service()
    outcome = _call(service, {
        "market_snapshot_id": "other-market", "as_of": STAMP.isoformat(),
        "candidate_universe_snapshot_id": "candidate-1",
        "candidates": [{"symbol": "123001"}], "entry_authorized": True,
    })
    assert outcome.candidate_snapshot_attached is False
    assert adapter.context.candidate_universe == ()
    assert adapter.context.candidate_universe_snapshot_id is None
    assert adapter.context.market_snapshot_id == "market-snapshot"
    assert outcome.context_provenance["new_entry_fail_closed"] is True


def test_paper_service_attaches_only_an_approved_same_snapshot_candidate_pool():
    service, adapter = _service()
    rows = [{"symbol": "123001", "market_snapshot_id": "market-snapshot"}]
    outcome = _call(service, {
        "market_snapshot_id": "market-snapshot", "as_of": STAMP.isoformat(),
        "candidate_universe_snapshot_id": "candidate-1",
        "candidates": rows, "entry_authorized": True,
    })
    assert outcome.candidate_snapshot_attached is True
    assert adapter.context.candidate_universe == tuple(rows)
    assert adapter.context.candidate_universe_snapshot_id == "candidate-1"
    assert adapter.context.features["__meta__"]["market_snapshot_id"] == "market-snapshot"
