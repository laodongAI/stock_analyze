from datetime import datetime, timedelta, timezone

import pytest

from backend.strategy_v2.application.cb5m_replay_scheduler import CB5MReplayScheduler
from backend.strategy_v2.infrastructure.cb5m_replay_task_repository import CB5MReplayTaskRepository


def _enqueue(repository):
    now = datetime.now(timezone.utc)
    assert repository.enqueue(
        signal_id="signal-1", pool_tier="LINKAGE_CORE",
        strategy_id="cb5m_accumulation_breakout_v1", strategy_version=2,
        symbol="123456", scope_id="shadow", window_bars=6,
        source_batch_id="batch-1", trigger_exchange_ts=now,
        entry_price=100.0, breakout_bar_low=98.0,
    ) is True
    return now


def test_replay_queue_enqueue_is_idempotent_and_claim_is_fenced(tmp_path):
    repository = CB5MReplayTaskRepository(str(tmp_path / "strategy.db"))
    now = _enqueue(repository)
    assert repository.enqueue(
        signal_id="signal-1", pool_tier="LINKAGE_CORE",
        strategy_id="cb5m_accumulation_breakout_v1", strategy_version=2,
        symbol="123456", scope_id="shadow", window_bars=6,
        source_batch_id="batch-1", trigger_exchange_ts=now,
        entry_price=100.0, breakout_bar_low=98.0,
    ) is False

    first = repository.claim_next(worker_id="worker-a", now_utc=now + timedelta(seconds=1), lease_seconds=10)
    assert first is not None
    second = repository.claim_next(
        worker_id="worker-b", now_utc=now + timedelta(seconds=13), lease_seconds=10,
    )
    assert second is not None
    assert second["fencing_token"] == first["fencing_token"] + 1
    with pytest.raises(ValueError, match="replay_task_lease_lost"):
        repository.complete(
            task_id=first["task_id"], worker_id="worker-a",
            fencing_token=first["fencing_token"], result_event_id="evaluation-1",
            now_utc=now + timedelta(seconds=12),
        )


def test_replay_scheduler_reschedules_when_future_window_is_not_ready(tmp_path):
    repository = CB5MReplayTaskRepository(str(tmp_path / "strategy.db"))
    now = _enqueue(repository)

    class Pipeline:
        def append_window_evaluation(self, **kwargs):
            raise AssertionError("pipeline must not run without a complete replay window")

    scheduler = CB5MReplayScheduler(repository, Pipeline())
    result = scheduler.run_once(
        worker_id="replay-worker", context_loader=lambda task: None,
        now_utc=now + timedelta(seconds=1), retry_after_seconds=5,
    )
    assert result["status"] == "PENDING"
    assert result["reason"] == "WINDOW_NOT_READY"
    assert repository.list_tasks(status="PENDING")[0]["last_error"] == "REPLAY_WINDOW_NOT_READY_OR_BAR_GAP"


def test_replay_scheduler_completes_only_after_pipeline_appends_evaluation(tmp_path):
    repository = CB5MReplayTaskRepository(str(tmp_path / "strategy.db"))
    now = _enqueue(repository)

    class Pipeline:
        def __init__(self):
            self.kwargs = None

        def append_window_evaluation(self, **kwargs):
            self.kwargs = kwargs
            return {
                "evaluation": {"completed": True},
                "event_id": "evaluation:signal-1:6bars:complete",
                "round_trip_executable": True,
            }

    pipeline = Pipeline()
    scheduler = CB5MReplayScheduler(repository, pipeline)
    def load_context(task):
        bars = []
        for index in range(6):
            exchange_ts = now + timedelta(minutes=5 * (index + 1))
            bars.append({
                "symbol": "123456",
                "exchange_ts": exchange_ts.isoformat(),
                "ingested_ts": (exchange_ts + timedelta(seconds=2)).isoformat(),
                "source_provider": "eastmoney_push2his", "source_batch_id": f"batch-{index}",
                "provider_contract_status": "VERIFIED",
                "provider_contract_version": "eastmoney-push2his-v1",
                "provider_evidence_id": f"bond-evidence-{index}",
                "time_semantics": "EXCHANGE_EVENT",
                "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.5,
                "volume": 1000.0, "completed": True,
                "volume_source": "eastmoney_push2his", "volume_unit": "手",
                "volume_mode": "per_bar", "volume_period": "5",
                "underlying_provider_contract_status": "VERIFIED",
                "underlying_provider_contract_version": "stock-v1",
                "underlying_provider_evidence_id": f"stock-evidence-{index}",
                "underlying_exchange_ts": exchange_ts.isoformat(),
                "underlying_change_pct": 0.2,
            })
        return {"bars_after_trigger": bars}

    result = scheduler.run_once(
        worker_id="replay-worker", context_loader=load_context,
        now_utc=now + timedelta(seconds=1),
    )
    assert result["status"] == "COMPLETED"
    assert result["processed"] is True
    assert pipeline.kwargs["window_bars"] == 6
    assert repository.list_tasks(status="COMPLETED")[0]["result_event_id"] == result["result_event_id"]
