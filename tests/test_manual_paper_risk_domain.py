import pytest

from domains.trading.manual_paper_risk import assess_manual_buy_risk


def test_manual_buy_risk_sizes_position_from_two_percent_equity_budget():
    result = assess_manual_buy_risk(
        equity=100_000,
        limit_price=100,
        stop_price=99,
        quantity=100,
        commission_rate=0.0001,
        slippage_rate=0.001,
    )

    assert result["equity"] == 100_000
    assert result["risk_budget"] == 2_000
    assert result["risk_per_bond"] == pytest.approx(1.23)
    assert result["risk_amount"] == pytest.approx(123)
    assert result["risk_pct"] == pytest.approx(0.00123)
    assert result["max_quantity"] == 1_620


def test_manual_buy_risk_rejects_invalid_stop_and_negative_costs():
    with pytest.raises(ValueError, match="止损价"):
        assess_manual_buy_risk(
            equity=100_000, limit_price=100, stop_price=100,
            quantity=100, commission_rate=0.0001, slippage_rate=0.001,
        )

    with pytest.raises(ValueError, match="不能为负数"):
        assess_manual_buy_risk(
            equity=100_000, limit_price=100, stop_price=99,
            quantity=100, commission_rate=-0.1, slippage_rate=0.001,
        )


def test_manual_buy_risk_with_zero_equity_has_no_sizing_capacity():
    result = assess_manual_buy_risk(
        equity=0, limit_price=100, stop_price=99,
        quantity=10, commission_rate=0.0001, slippage_rate=0.001,
    )

    assert result["risk_budget"] == 0
    assert result["risk_amount"] == pytest.approx(12.3)
    assert result["risk_pct"] == 1.0
    assert result["max_quantity"] == 0


@pytest.mark.parametrize("stop, capacity", [(80.11, 100), (80.01, 100), (79.91, 90)])
def test_risk_at_199_200_201_basis_points(stop, capacity):
    result = assess_manual_buy_risk(equity=100000, limit_price=100, stop_price=stop,
                                    quantity=100, commission_rate=0, slippage_rate=0)
    assert result["max_quantity"] == capacity


@pytest.mark.parametrize("changes", [
    {"price": True}, {"stop": None}, {"equity": float("nan")}, {"slippage_rate": float("inf")},
    {"risk_fraction": 0.02001}, {"risk_fraction": 0}, {"lot_size": True},
])
def test_shared_budget_rejects_invalid_inputs(changes):
    from domains.trading.order_risk import buy_budget

    inputs = dict(equity=100000, price=100, stop=99, commission_rate=0, slippage_rate=0)
    with pytest.raises(ValueError):
        buy_budget(**{**inputs, **changes})
