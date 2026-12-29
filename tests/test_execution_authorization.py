from stock_analysis.execution_authorization import (
    authorization_snapshot,
    require_live_submission,
)


def test_live_submission_is_disabled_by_default(monkeypatch):
    for name in (
        "FEATURE_EVALUATION_WIRED",
        "LIVE_SIGNAL_ELIGIBLE",
        "EXECUTION_AUTHORIZED",
        "ORDER_SUBMISSION",
    ):
        monkeypatch.delenv(name, raising=False)

    state = authorization_snapshot()
    assert state["policy"] == "FAIL_CLOSED"
    assert state["live_submission_allowed"] is False
    assert state["flags"] == {
        "feature_evaluation_wired": False,
        "live_signal_eligible": False,
        "execution_authorized": False,
        "order_submission": False,
    }
    try:
        require_live_submission()
    except ValueError as exc:
        assert "execution_authorized=false" in str(exc)
        assert "order_submission=false" in str(exc)
    else:
        raise AssertionError("live submission must remain blocked")


def test_manual_live_submission_requires_both_execution_switches(monkeypatch):
    monkeypatch.setenv("EXECUTION_AUTHORIZED", "true")
    monkeypatch.setenv("ORDER_SUBMISSION", "1")
    monkeypatch.setenv("FEATURE_EVALUATION_WIRED", "false")
    monkeypatch.setenv("LIVE_SIGNAL_ELIGIBLE", "false")

    require_live_submission(signal_driven=False)


def test_signal_driven_submission_requires_all_four_switches(monkeypatch):
    monkeypatch.setenv("EXECUTION_AUTHORIZED", "true")
    monkeypatch.setenv("ORDER_SUBMISSION", "true")
    monkeypatch.setenv("FEATURE_EVALUATION_WIRED", "true")
    monkeypatch.setenv("LIVE_SIGNAL_ELIGIBLE", "false")

    try:
        require_live_submission(signal_driven=True)
    except ValueError as exc:
        assert "live_signal_eligible=false" in str(exc)
    else:
        raise AssertionError("signal-driven submission must be blocked")
