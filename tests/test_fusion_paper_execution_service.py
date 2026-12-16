from infrastructure.legacy.fusion_paper_execution_gateway import LegacyFusionPaperExecutionGateway
from application.services.fusion_paper_execution import FusionPaperExecutionService


class FakeFusionLive:
    def __init__(self):
        self.calls = []
        self.approval = {"variant_key": "v1"}
        self.candidate_result = {
            "allowed": True, "code": "123456", "as_of": "2026-12-15T10:00:00+08:00",
            "signal_score": 0.9, "quantity": 20, "estimated_amount": 2000,
            "reasons": ["risk passed"],
        }

    def select_approved_variant(self, *args, **kwargs):
        self.calls.append(("select", args, kwargs))
        return self.approval

    def evaluate_live_candidate(self, *args, **kwargs):
        self.calls.append(("evaluate", args, kwargs))
        return dict(self.candidate_result)

    def record_paper_event(self, *args, **kwargs):
        self.calls.append(("event", args, kwargs))
        return {"event_id": "evt-1"}

    def approve_live_variant(self, *args, **kwargs):
        self.calls.append(("approve", args, kwargs))
        return {"approved": args[6]}

    def open_paper_position(self, *args, **kwargs):
        self.calls.append(("open", args, kwargs))
        return {"position_id": "pos-1"}

    def enqueue_paper_exit_order(self, *args, **kwargs):
        self.calls.append(("exit", args, kwargs))
        return {"order_id": "exit-1"}

    def close_paper_position(self, *args, **kwargs):
        self.calls.append(("close", args, kwargs))
        return {"closed": True}

    def enqueue_paper_order(self, *args, **kwargs):
        self.calls.append(("order", args, kwargs))
        return {"order_id": "order-1"}

    def apply_paper_fill(self, *args, **kwargs):
        self.calls.append(("fill", args, kwargs))
        return {"filled": True}

    def cancel_paper_order(self, *args, **kwargs):
        self.calls.append(("cancel", args, kwargs))
        return {"cancelled": True}


def _service():
    fake = FakeFusionLive()

    def evaluate_candidate_policy(snapshot, account, policy, approval):
        fake.calls.append(("evaluate", (snapshot, account, policy, approval), {}))
        return dict(fake.candidate_result)

    return FusionPaperExecutionService(
        LegacyFusionPaperExecutionGateway(fake),
        evaluate_candidate_policy=evaluate_candidate_policy,
    ), fake


def test_evaluate_candidate_requires_exact_approved_variant_and_records_decision():
    service, fake = _service()
    result = service.evaluate_candidate({
        "snapshot": {
            "strategy_id": "demo", "strategy_version": 2,
            "market_regime": "bull", "variant_key": "not-v1", "price": 100,
        },
        "account": {"cash": 10000},
        "policy": {"max_position": 0.2},
    })

    assert fake.calls[0][0] == "select"
    assert fake.calls[1][0] == "evaluate"
    assert fake.calls[1][1][3] is None
    assert fake.calls[2][0] == "event"
    assert result["event"] == {"event_id": "evt-1"}


def test_evaluate_candidate_attaches_matching_approval_to_result_and_event():
    service, fake = _service()
    result = service.evaluate_candidate({
        "snapshot": {
            "strategy_id": "demo", "strategy_version": 2,
            "market_regime": "bull", "variant_key": "v1", "price": 100,
        },
        "account": {}, "policy": {},
    })

    assert result["selected_variant"] == {"variant_key": "v1"}
    assert fake.calls[1][1][3] == {"variant_key": "v1"}
    event = fake.calls[2][1][0]
    assert event["event_type"] == "signal"
    assert event["decision"] is result


def test_execution_commands_preserve_ledger_argument_mapping():
    service, fake = _service()
    service.enqueue_order({
        "strategy_id": "demo", "version": 3, "code": "123456",
        "market_regime": "sideways", "variant_key": "v2",
        "signal_at": "signal", "expires_at": "expiry", "quantity": 30,
    })
    service.apply_fill({
        "order_id": "o1", "bar_at": "fill", "price": 100,
        "quantity": 10, "fee": 1, "slippage": 0.1,
        "bar_volume": 1000, "max_participation": 0.03, "bar_period": "5",
    })

    order = fake.calls[0]
    fill = fake.calls[1]
    assert order[0] == "order"
    assert order[1] == ("demo", 3, "123456", "sideways", "v2", "signal", "expiry", 30)
    assert fill[0] == "fill"
    assert fill[1] == ("o1", "fill", 100.0, 10, 1.0, 0.1)
    assert fill[2]["max_participation"] == 0.03
    assert fill[2]["bar_period"] == "5"


def test_variant_selection_rejects_unknown_market_regime():
    service, fake = _service()
    try:
        service.select_variant("demo", 1, "unknown")
    except ValueError as exc:
        assert "市场状态不合法" in str(exc)
    else:
        raise AssertionError("invalid market regime should be rejected")
    assert fake.calls == []
