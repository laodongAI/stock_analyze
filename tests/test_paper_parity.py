import sqlite3
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from server.routers import backtest
from stock_analysis import fusion_live


def test_parity_endpoint_matches_same_bar_signal_fill_and_fee(monkeypatch):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(fusion_live.store, "connect", lambda: connection)
    fusion_live.ensure_schema()
    fusion_live.approve_live_variant(
        "parity-demo", 1, "bull", "baseline", "balanced",
        {"oos": True}, True, force=True,
    )
    tz = ZoneInfo("Asia/Shanghai")
    signal_at = datetime(2026, 12, 3, 9, 39, tzinfo=tz)
    fill_at = datetime(2026, 12, 3, 9, 40, tzinfo=tz)
    signal_utc = signal_at.astimezone(timezone.utc).isoformat()
    fill_utc = fill_at.astimezone(timezone.utc).isoformat()
    order = fusion_live.enqueue_paper_order(
        "parity-demo", 1, "123456", "bull", "baseline",
        signal_utc, datetime(2026, 12, 3, 9, 42, tzinfo=tz).astimezone(timezone.utc).isoformat(), 10,
    )
    fusion_live.apply_paper_fill(
        order["order_id"], fill_utc, 100, 10, fee=0.5, slippage=0,
        volume_metadata={"source": "eastmoney_push2his", "unit": "手",
                         "mode": "per_bar", "period": "1"},
        bar_volume=100, max_participation=0.05, bar_period="1",
    )
    fusion_live.record_paper_event({
        "event_type": "signal", "code": "123456", "strategy_id": "parity-demo",
        "strategy_version": 1, "occurred_at": signal_utc,
        "market_regime": "bull", "reason": "test buy",
        "decision": {"behavior": {"action": "BUY"}},
    })
    monkeypatch.setattr(backtest, "run_shared_strategy_regression", lambda body: {
        "strategy": {"strategy_id": "parity-demo", "strategy_version": 1},
        "data_range": ["2026-12-03 09:30:00", "2026-12-03 09:45:00"],
        "metrics": {"final_equity": 100000},
        "trades": [],
        "signal_records": [{
            "action": "BUY", "signal_at": "2026-12-03 09:39:00",
        }],
        "fill_records": [{
            "side": "BUY", "signal_at": "2026-12-03 09:39:00",
            "bar_at": "2026-12-03 09:40:00", "reference_price": 100,
            "effective_price": 100, "quantity": 10, "fee": 0.5,
            "slippage": 0,
        }],
        "execution_model": {"execution_primitives": "paper_execution.shared_v1"},
    })
    result = backtest.compare_historical_and_live_paper({
        "strategy_id": "parity-demo", "strategy_version": 1, "code": "123456",
    })
    assert result["status"] == "matched"
    assert result["comparison"]["matched_signal_count"] == 1
    assert result["comparison"]["matched_fill_count"] == 1
    assert result["comparison"]["fee_diff"] == 0
