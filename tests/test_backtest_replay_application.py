from backend.strategy_v2.application.backtest_replay_indicators import replay_ema, replay_indicators
from backend.strategy_v2.application.backtest_timeline import BacktestTimelineQueryService


def test_replay_ema_is_deterministic_and_preserves_bar_count():
    assert replay_ema([], 12) == []
    values = replay_ema([1.0, 2.0, 3.0], 3)
    assert len(values) == 3
    assert values[0] == 1.0
    assert values[1] == 1.5


def test_replay_indicators_align_every_output_to_input_bars():
    highs = [10.0 + i for i in range(25)]
    lows = [8.0 + i for i in range(25)]
    closes = [9.0 + i for i in range(25)]
    result = replay_indicators(highs, lows, closes)
    assert all(len(values) == len(closes) for values in result.values())
    assert result["ma5"][3] is None
    assert result["ma5"][4] == 11.0
    assert result["rsi"][13] is None
    assert result["rsi"][14] == 100.0


def test_replay_indicators_reject_misaligned_ohlc():
    try:
        replay_indicators([2.0], [1.0, 0.5], [1.5])
    except ValueError as exc:
        assert "长度必须一致" in str(exc)
    else:
        raise AssertionError("misaligned bars must be rejected")


class _Runs:
    def get_run(self, run_id):
        return {"run_id": run_id, "snapshot_id": "snap-1", "account_id": "acct-1"}

    def list_events(self, run_id):
        return [{
            "event_id": "run-1", "event_type": "DECISION_EVALUATED",
            "created_at": "2026-01-01T01:00:02+00:00",
            "payload": {"bar_timestamp": "2026-01-01T09:00:00+08:00"},
        }]


class _Accounts:
    def list_account_events(self, account_id, *, run_id):
        return [{
            "event_id": "fill-1", "event_type": "FILL_RECORDED",
            "created_at": "2026-01-01T01:00:03+00:00",
            "payload": {"fill_timestamp": "2026-01-01T09:00:01+08:00"},
            "reference_id": "order-1",
        }]


def test_timeline_keeps_market_time_distinct_from_recorded_time():
    service = BacktestTimelineQueryService(
        run_repository=_Runs(), paper_account_repository=_Accounts(),
    )
    result = service.get_timeline("run-1")
    assert result["events"][0]["event_time_kind"] == "market_bar"
    assert result["events"][1]["event_time_kind"] == "market_fill"
    assert result["events"][0]["recorded_at"] == "2026-01-01T01:00:02+00:00"
    assert result["time_semantics"]["recorded_at"]
