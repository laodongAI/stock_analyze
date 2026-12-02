import pandas as pd

from stock_analysis.paper_market_regime import evaluate_growth_index_regime


def _bars(values, volume=None):
    count = len(values)
    return pd.DataFrame({
        "datetime": pd.date_range("2026-12-01 09:30", periods=count, freq="15min"),
        "close": values,
        "volume": volume or [1000.0] * count,
    })


def test_growth_index_missing_data_blocks_buy_environment():
    result = evaluate_growth_index_regime(pd.DataFrame())
    assert result["available"] is False
    assert result["buy_environment"] is False
    assert result["risk_off"] is False


def test_growth_index_rising_red_zone_with_volume_confirms_buy_environment():
    values = [100 + i * 0.2 for i in range(45)]
    volume = [1000.0] * 44 + [1800.0]
    result = evaluate_growth_index_regime(_bars(values, volume))
    assert result["index_15m"]["regime"] == "red"
    assert result["buy_environment"] is True
    assert result["risk_off"] is False


def test_growth_index_falling_green_zone_enables_risk_off():
    values = [110 - i * 0.2 for i in range(45)]
    result = evaluate_growth_index_regime(_bars(values))
    assert result["index_15m"]["regime"] == "green"
    assert result["risk_off"] is True
    assert result["buy_environment"] is False
