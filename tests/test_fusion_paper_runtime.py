from datetime import datetime

from application.services.fusion_paper_runtime import FusionPaperRuntime


class StopAfterOneWait:
    def __init__(self):
        self.waits = 0
        self.timeout = None

    def is_set(self):
        return self.waits > 0

    def wait(self, timeout):
        self.waits += 1
        self.timeout = timeout


def test_runtime_orchestrates_workers_in_legacy_order_and_records_status():
    calls = []
    exchange_now = datetime(2026, 12, 15, 15, 6)
    wall_now = datetime(2026, 12, 15, 7, 6)
    gate = {"available": True, "buy_environment": True}
    runtime = FusionPaperRuntime(
        scan=lambda: calls.append("scan") or {"growth_index_gate": gate},
        exits=lambda: calls.append("exits") or {"closed": 1},
        match_orders=lambda: calls.append("match") or {"filled": 2},
        match_manual_orders=lambda: calls.append("manual") or {"filled": 3},
        evaluate_degradation=lambda: calls.append("degradation") or {"alerts": 0},
        market_gate=lambda: calls.append("market_gate") or {},
        exchange_now=lambda: exchange_now,
        is_trading_day=lambda day: True,
        is_trading_time=lambda: True,
        generate_daily_report=lambda day: calls.append(("daily_report", day)),
        record_equity_snapshots=lambda: calls.append("equity") or {"accounts": 1},
        interval_seconds=1,
        wall_clock=lambda: wall_now,
    )
    stop = StopAfterOneWait()
    runtime._stop_event = stop

    runtime._loop()

    assert calls == [
        ("daily_report", exchange_now.date()),
        "scan",
        "exits",
        "match",
        "manual",
        "degradation",
        "equity",
    ]
    assert stop.timeout == 5
    assert runtime.last_market_gate == gate
    assert runtime.last_result == {
        "scan": {"growth_index_gate": gate},
        "exits": {"closed": 1},
        "match": {"filled": 2},
        "manual_match": {"filled": 3},
        "degradation": {"alerts": 0},
        "equity_snapshot": {"accounts": 1},
    }
    assert runtime.last_scan_at == wall_now.isoformat(timespec="seconds")
    assert runtime.last_error is None
    assert runtime.interval_seconds == 5
