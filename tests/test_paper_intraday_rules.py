import pandas as pd

from stock_analysis.paper_intraday_rules import evaluate_intraday


def test_intraday_rules_fail_closed_without_completed_bars():
    result = evaluate_intraday(pd.DataFrame(), pd.DataFrame())
    assert result["action"] == "HOLD"
    assert result["stage"] == "data_blocked"
    assert "禁止生成交易信号" in result["reason"]


def test_intraday_rules_report_rule_version_when_data_insufficient():
    frame = pd.DataFrame({
        "datetime": pd.date_range("2026-12-01 09:30", periods=10, freq="5min"),
        "open": [100.0] * 10,
        "high": [101.0] * 10,
        "low": [99.0] * 10,
        "close": [100.0] * 10,
        "volume": [1000.0] * 10,
    })
    result = evaluate_intraday(frame, frame)
    assert result["action"] == "HOLD"
    assert result["stage"] == "data_blocked"
