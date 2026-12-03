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
    fill_at = datetime.now(tz).replace(second=0, microsecond=0)
    signal_at = fill_at - __import__("datetime").timedelta(minutes=1)
    expiry_at = fill_at + __import__("datetime").timedelta(minutes=2)
    signal_utc = signal_at.astimezone(timezone.utc).isoformat()
    fill_utc = fill_at.astimezone(timezone.utc).isoformat()
    order = fusion_live.enqueue_paper_order(
        "parity-demo", 1, "123456", "bull", "baseline",
        signal_utc, expiry_at.astimezone(timezone.utc).isoformat(), 10,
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
    signal_text = signal_at.strftime("%Y-%m-%d %H:%M:%S")
    fill_text = fill_at.strftime("%Y-%m-%d %H:%M:%S")
    range_start = (signal_at - __import__("datetime").timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S")
    range_end = (fill_at + __import__("datetime").timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S")
    monkeypatch.setattr(backtest, "run_shared_strategy_regression", lambda body: {
        "strategy": {"strategy_id": "parity-demo", "strategy_version": 1},
        "data_range": [range_start, range_end],
        "metrics": {"final_equity": 100000},
        "trades": [],
        "signal_records": [{
            "action": "BUY", "signal_at": signal_text,
        }],
        "fill_records": [{
            "side": "BUY", "signal_at": signal_text,
            "bar_at": fill_text, "reference_price": 100,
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



def test_fill_comparator_requires_same_signal_side_and_execution_bar():
    from stock_analysis.paper_parity import compare_fill_records

    historical = [{
        "signal_at": "2026-12-03 09:39:00", "side": "BUY",
        "bar_at": "2026-12-03 09:40:00", "quantity": 100,
        "effective_price": 100.1, "fee": 5.005,
    }]
    live = [{
        "signal_at": "2026-12-03T01:39:00+00:00", "side": "BUY",
        "bar_at": "2026-12-03T01:40:00+00:00", "quantity": 100,
        "price": 100.0, "slippage": 0.001, "fee": 5.005,
    }]
    matched = compare_fill_records(historical, live)
    assert matched["status"] == "matched"
    assert matched["matched_count"] == 1

    live[0]["signal_at"] = "2026-12-03T01:38:00+00:00"
    unmatched = compare_fill_records(historical, live)
    assert unmatched["status"] == "mismatch"
    # 信号时刻错开后两侧各剩一条「仅本侧存在」的记录；实现按 key 排序输出
    # （01:38 live_only 在前、01:39 historical_only 在后），断言不应依赖数组顺序。
    types = {m["type"] for m in unmatched["mismatches"]}
    assert types == {"historical_only", "live_only"}


def test_fill_comparator_exposes_partial_fill_and_fee_mismatches():
    from stock_analysis.paper_parity import compare_fill_records

    historical = [{
        "signal_at": "2026-12-03 09:39:00", "side": "BUY",
        "bar_at": "2026-12-03 09:40:00", "quantity": 100,
        "effective_price": 100.1, "fee": 5.005,
    }]
    live = [{
        "signal_at": "2026-12-03T01:39:00+00:00", "side": "BUY",
        "bar_at": "2026-12-03T01:40:00+00:00", "quantity": 90,
        "price": 100.0, "slippage": 0.002, "fee": 6.0,
    }]
    result = compare_fill_records(historical, live)
    assert result["status"] == "mismatch"
    assert {"quantity", "effective_price", "fee"} <= set(
        result["mismatches"][0]["differences"]
    )
