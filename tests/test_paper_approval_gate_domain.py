from domains.trading.approval_gate import evaluate_approval_gate


def test_approval_gate_requires_minimum_days_and_closed_trades():
    result = evaluate_approval_gate(
        {"paper_days": 2, "closed_trades": 3, "win_rate": 0.8, "avg_pnl": 1.0},
        min_days=5, min_trades=10, min_winrate=0.55, min_avg_pnl=0.0,
    )

    assert result["passed"] is False
    assert len(result["fail_reasons"]) == 2


def test_approval_gate_checks_win_rate_and_average_pnl_after_sample_size():
    result = evaluate_approval_gate(
        {"paper_days": 10, "closed_trades": 20, "win_rate": 0.4, "avg_pnl": -1.0},
        min_days=5, min_trades=10, min_winrate=0.55, min_avg_pnl=0.0,
    )

    assert result["passed"] is False
    assert len(result["fail_reasons"]) == 2


def test_approval_gate_passes_sufficient_positive_paper_sample():
    result = evaluate_approval_gate(
        {"paper_days": 10, "closed_trades": 20, "win_rate": 0.7, "avg_pnl": 1.2},
        min_days=5, min_trades=10, min_winrate=0.55, min_avg_pnl=0.0,
    )

    assert result["passed"] is True
    assert result["fail_reasons"] == []
