from datetime import datetime, timezone

import pytest

from domains.trading.paper_risk import evaluate_live_candidate


def _inputs():
    return (
        {
            "code": "123456",
            "as_of": "2026-12-16T00:00:00+00:00",
            "price": 100,
            "volume": 10000,
            "amount": 2_000_000,
            "premium": 10,
            "remaining_scale": 10,
            "signal_score": 0.8,
            "market_regime": "bull",
            "strategy_id": "demo",
            "strategy_version": 2,
            "variant_key": "v1",
        },
        {
            "equity": 100000,
            "available_cash": 100000,
            "exposure_ratio": 0,
            "daily_loss_ratio": 0,
        },
        {
            "max_quote_age_seconds": 30,
            "min_volume": 1,
            "min_amount": 1_000_000,
            "max_premium": 40,
            "min_remaining_scale": 0,
            "max_total_exposure": 0.5,
            "max_single_position": 0.1,
            "max_daily_loss": 0.03,
        },
    )


def test_paper_risk_policy_returns_sized_paper_only_candidate():
    snapshot, account, policy = _inputs()
    result = evaluate_live_candidate(
        snapshot, account, policy, {"approved": True},
        now=datetime(2026, 12, 16, 0, 0, 10, tzinfo=timezone.utc),
    )

    assert result["allowed"] is True
    assert result["quantity"] == 80
    assert result["estimated_amount"] == 8000
    assert result["paper_only"] is True


def test_paper_risk_policy_fails_closed_without_approval():
    snapshot, account, policy = _inputs()
    result = evaluate_live_candidate(
        snapshot, account, policy, None,
        now=datetime(2026, 12, 16, 0, 0, 10, tzinfo=timezone.utc),
    )

    assert result["allowed"] is False
    assert "该策略版本/市场状态尚无通过样本外验证的人工批准记录" in result["reasons"]
    assert result["quantity"] == 0


def test_paper_risk_policy_rejects_future_quote_timestamp():
    snapshot, account, policy = _inputs()
    snapshot["as_of"] = "2026-12-16T00:00:20+00:00"
    result = evaluate_live_candidate(
        snapshot, account, policy, {"approved": True},
        now=datetime(2026, 12, 16, 0, 0, 10, tzinfo=timezone.utc),
    )

    assert result["allowed"] is False
    assert "行情时间戳来自未来，拒绝使用" in result["reasons"]


def test_paper_risk_policy_rejects_missing_timestamp():
    snapshot, account, policy = _inputs()
    snapshot["as_of"] = None

    with pytest.raises(ValueError, match="ISO-8601"):
        evaluate_live_candidate(snapshot, account, policy, {"approved": True})
