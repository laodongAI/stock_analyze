from application.services.fusion_paper_entry_decision import FusionPaperEntryDecisionService


def _service(strategy_result, target_ratio=1.0, risk_result=None):
    calls = {"risk": []}

    def evaluate_strategy(*args, **kwargs):
        return strategy_result

    def evaluate_capacity(*args, **kwargs):
        calls["risk"].append((args, kwargs))
        return risk_result or {"allowed": True, "target_quantity": args[5]}

    service = FusionPaperEntryDecisionService(
        evaluate_strategy=evaluate_strategy,
        target_position_ratio=lambda decision, current: target_ratio,
        evaluate_entry_capacity=evaluate_capacity,
    )
    return service, calls


def _arguments(**overrides):
    values = {
        "bars": object(),
        "now": object(),
        "stock_1m": None,
        "market_5m": None,
        "market_15m": None,
        "previous_day": None,
        "strategy_config": {},
        "current_ratio": 0.0,
        "current_quantity": 0,
        "configured_quantity": 100,
        "account_snapshot": {"account_id": "demo@1"},
        "strategy_id": "demo",
        "strategy_version": 1,
        "code": "123456",
        "current_price": 100.0,
        "stop_loss_pct": 0.02,
        "max_single_position_ratio": 0.2,
        "max_total_exposure": 0.8,
        "max_daily_loss_ratio": 0.03,
        "max_trade_risk_ratio": 0.02,
    }
    values.update(overrides)
    return values


def test_non_buy_or_unavailable_fusion_decision_does_not_call_risk_gate():
    service, calls = _service({
        "action": "HOLD",
        "runtime": {"fusion_available": True},
    })

    result = service.evaluate(**_arguments())

    assert result["actionable"] is False
    assert result["risk"] is None
    assert calls["risk"] == []


def test_first_entry_is_capped_at_twenty_percent_before_risk_gate():
    service, calls = _service({
        "action": "BUY",
        "runtime": {"fusion_available": True},
    }, target_ratio=1.0)

    result = service.evaluate(**_arguments())

    assert result["actionable"] is True
    assert result["target_quantity"] == 20
    assert calls["risk"][0][0][5] == 20


def test_existing_position_uses_stage_target_and_risk_adjusted_quantity():
    service, calls = _service({
        "action": "BUY",
        "runtime": {"fusion_available": True},
    }, target_ratio=0.5, risk_result={"allowed": True, "target_quantity": 40})

    result = service.evaluate(**_arguments(
        current_quantity=20,
        current_ratio=0.2,
    ))

    assert result["target_quantity"] == 40
    assert calls["risk"][0][0][4:6] == (20, 50)


def test_risk_rejection_is_returned_without_rewriting_risk_result():
    rejected = {"allowed": False, "reason": "daily loss limit"}
    service, _ = _service({
        "action": "BUY",
        "runtime": {"fusion_available": True},
    }, risk_result=rejected)

    result = service.evaluate(**_arguments())

    assert result["actionable"] is True
    assert result["risk"] is rejected

def test_missing_signal_bar_is_rejected_before_risk_evaluation():
    service, calls = _service({
        "action": "BUY",
        "runtime": {"fusion_available": True},
    })

    result = service.evaluate(**_arguments())

    assert result["actionable"] is False
    assert result["missing_signal_bar"] is True
    assert result["risk"] is None
    assert calls["risk"] == []
