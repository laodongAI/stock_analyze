from __future__ import annotations

from backend.strategy_v2.api import router
from backend.strategy_v2.application.backtest_timeline import BacktestTimelineQueryService


class _RunRepository:
    def get_run(self, run_id):
        return {
            "run_id": run_id, "snapshot_id": "snapshot-1",
            "account_id": "account-1", "status": "completed",
        }

    def list_events(self, run_id):
        return [
            {
                "event_id": "decision-1", "event_type": "DECISION_EVALUATED",
                "created_at": "2026-04-01T10:00:01+00:00",
                "payload": {"bar_timestamp": "2026-04-01T10:00:00+00:00", "signal": "BUY"},
            },
        ]


class _AccountRepository:
    def list_account_events(self, account_id, *, run_id=None):
        return [
            {
                "event_id": "order-1", "event_type": "ORDER_SUBMITTED",
                "created_at": "2026-04-01T10:00:02+00:00",
                "reference_id": "order-id-1", "run_id": run_id,
                "snapshot_id": "snapshot-1", "symbol": "123001", "side": "BUY",
                "payload": {"order_id": "order-id-1", "signal_timestamp": "2026-04-01T10:00:00+00:00"},
            },
            {
                "event_id": "fill-1", "event_type": "FILL_RECORDED",
                "created_at": "2026-04-01T10:05:01+00:00",
                "reference_id": "fill-id-1", "run_id": run_id,
                "snapshot_id": "snapshot-1", "symbol": "123001", "side": "BUY",
                "payload": {
                    "order_id": "order-id-1", "fill_timestamp": "2026-04-01T10:05:00+00:00",
                    "fill_quantity": 10,
                },
            },
            {
                "event_id": "cancel-1", "event_type": "ORDER_CANCELLED",
                "created_at": "2026-04-01T10:06:00+00:00",
                "reference_id": "order-id-1", "run_id": run_id,
                "snapshot_id": "snapshot-1", "symbol": "123001", "side": "BUY",
                "payload": {"order_id": "order-id-1", "remaining_quantity": 10},
            },
        ]


def test_run_timeline_merges_market_and_ledger_clocks_without_conflating_them(monkeypatch):
    monkeypatch.setattr(router, "backtest_timeline_query_service", lambda: BacktestTimelineQueryService(
        run_repository=_RunRepository(), paper_account_repository=_AccountRepository(),
    ))

    result = router.get_strategy_backtest_run_timeline("run-1")

    assert result["run_id"] == "run-1"
    assert result["snapshot_id"] == "snapshot-1"
    assert [item["event_type"] for item in result["events"]] == [
        "DECISION_EVALUATED", "ORDER_SUBMITTED", "FILL_RECORDED", "ORDER_CANCELLED",
    ]
    decision, submitted, fill, cancelled = result["events"]
    assert decision["event_at"] == "2026-04-01T10:00:00+00:00"
    assert decision["event_time_kind"] == "market_bar"
    assert decision["recorded_at"] == "2026-04-01T10:00:01+00:00"
    assert submitted["event_at"] == "2026-04-01T10:00:02+00:00"
    assert submitted["event_time_kind"] == "order_submitted_at"
    assert submitted["signal_at"] == "2026-04-01T10:00:00+00:00"
    assert submitted["payload"]["signal_timestamp"] == "2026-04-01T10:00:00+00:00"
    assert fill["event_at"] == "2026-04-01T10:05:00+00:00"
    assert fill["event_time_kind"] == "market_fill"
    assert fill["recorded_at"] == "2026-04-01T10:05:01+00:00"
    assert cancelled["event_at"] == "2026-04-01T10:06:00+00:00"
    assert cancelled["event_time_kind"] == "cancelled_at"
