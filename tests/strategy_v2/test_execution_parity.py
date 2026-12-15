from __future__ import annotations

from datetime import datetime, timedelta, timezone

from backend.strategy_v2.application.execution_parity import run_execution_bar_parity


def _case():
    signal = datetime(2026, 12, 15, 2, 0, tzinfo=timezone.utc)
    opened = signal
    closed = signal + timedelta(minutes=1)
    return {
        "signal_timestamp": signal,
        "side": "BUY",
        "quantity": 100,
        "lot_size": 10,
        "participation_rate": 0.05,
        "slippage_bps": 10.0,
        "fee_rate": 0.0005,
        "v1": {
            "expected_period": "1",
            "min_commission": 0.0,
            "bar": {
                "open": 100.0, "high": 101.0, "low": 99.0,
                "volume": 1000.0,
                "volume_source": "sina_kline", "volume_unit": "手",
                "volume_mode": "per_bar", "volume_period": "1",
            },
        },
        "v2": {
            "bar": {
                "timestamp": closed, "bar_open_timestamp": opened,
                "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
                "volume": 1000.0, "volume_unit": "手", "volume_multiplier": 10,
                "is_closed": True, "is_suspended": False,
                "volume_trusted": True, "status_trusted": True,
                "limits_trusted": True, "limit_up": 120.0, "limit_down": 80.0,
            },
        },
    }


def test_real_v1_v2_execution_adapters_match_quantity_price_and_fee():
    result = run_execution_bar_parity(_case())
    assert result["status"] == "parity"
    assert result["same_input"] is True
    assert result["outputs"]["v1"]["executable"] is True
    assert result["outputs"]["v1"]["quantity"] == 100
    assert result["outputs"]["v1"]["price"] == 100.1
    assert result["outputs"]["v1"]["fee"] == 5.005
    assert result["outputs"]["v1"] == result["outputs"]["v2"]
    assert result["acceptance_scope"] == "single_bar_executable_quantity_price_and_fee"
    assert result["multi_bar_order_lifecycle_claimed_equivalent"] is False


def test_real_v1_v2_execution_adapters_diverge_on_untrusted_volume_provenance():
    case = _case()
    case["v1"]["bar"]["volume_source"] = "unknown_provider"
    result = run_execution_bar_parity(case)
    assert result["status"] == "diverged"
    assert result["outputs"]["v1"]["executable"] is False
    assert result["outputs"]["v2"]["executable"] is True
    assert result["difference_count"] > 0
