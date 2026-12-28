"""Non-blocking, restartable CB5M replay evaluation worker tick."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from backend.strategy_v2.application.cb5m_provider_contract import TrustedCB5MBar
from backend.strategy_v2.application.cb5m_shadow_pipeline import CB5MShadowPipeline
from backend.domains.market.volume_provenance import validate_minute_volume_metadata
from backend.strategy_v2.domain.cb5m_state_machine import CB5MState
from backend.strategy_v2.infrastructure.cb5m_replay_task_repository import CB5MReplayTaskRepository


class CB5MReplayScheduler:
    """Processes one leased replay task per call; never owns the realtime scan loop.

    context_loader must read only completed, correctly ordered bars from a trusted
    source. It returns None while the requested 3/6-bar window is not ready.
    """

    def __init__(
        self, repository: CB5MReplayTaskRepository,
        pipeline: CB5MShadowPipeline,
    ) -> None:
        self._repository = repository
        self._pipeline = pipeline

    def run_once(
        self, *, worker_id: str,
        context_loader: Callable[[Mapping[str, Any]], Mapping[str, Any] | None],
        now_utc: datetime | None = None, lease_seconds: int = 30,
        retry_after_seconds: int = 30, max_attempts: int = 20,
    ) -> dict[str, Any]:
        now = now_utc or datetime.now(timezone.utc)
        task = self._repository.claim_next(
            worker_id=worker_id, now_utc=now, lease_seconds=lease_seconds,
        )
        if task is None:
            return {"status": "IDLE", "processed": False}
        task_id = task["task_id"]
        token = int(task["fencing_token"])
        try:
            context = context_loader(task)
            if context is None:
                status = self._repository.reschedule(
                    task_id=task_id, worker_id=worker_id, fencing_token=token,
                    reason="REPLAY_WINDOW_NOT_READY_OR_BAR_GAP",
                    retry_after_seconds=retry_after_seconds,
                    max_attempts=max_attempts, now_utc=datetime.now(timezone.utc),
                )
                return {"status": status, "processed": False, "reason": "WINDOW_NOT_READY"}
            bars = context.get("bars_after_trigger")
            if not isinstance(bars, (list, tuple)):
                raise ValueError("replay_context_bars_after_trigger_required")
            window_bars = int(task["window_bars"])
            if len(bars) < window_bars:
                status = self._repository.reschedule(
                    task_id=task_id, worker_id=worker_id, fencing_token=token,
                    reason="REPLAY_WINDOW_INCOMPLETE_OR_MISSING_BARS",
                    retry_after_seconds=retry_after_seconds,
                    max_attempts=max_attempts, now_utc=datetime.now(timezone.utc),
                )
                return {"status": status, "processed": False, "reason": "WINDOW_INCOMPLETE"}
            trigger_ts_check = datetime.fromisoformat(
                task["trigger_exchange_ts"].replace("Z", "+00:00")
            )
            trusted_bars = [
                TrustedCB5MBar.from_mapping(row) for row in bars[:window_bars]
            ]
            stamps = [bar.exchange_ts for bar in trusted_bars]
            if any(bar.symbol != task["symbol"] for bar in trusted_bars):
                raise ValueError("REPLAY_BAR_SYMBOL_MISMATCH")
            if len({bar.source_provider for bar in trusted_bars}) != 1:
                raise ValueError("REPLAY_PROVIDER_CHANGED_WITHIN_WINDOW")
            if len({bar.provider_contract_version for bar in trusted_bars}) != 1:
                raise ValueError("REPLAY_PROVIDER_CONTRACT_CHANGED_WITHIN_WINDOW")
            if any(stamp <= trigger_ts_check for stamp in stamps):
                raise ValueError("REPLAY_BAR_NOT_AFTER_TRIGGER")
            if (stamps[0] - trigger_ts_check).total_seconds() != 300:
                raise ValueError("REPLAY_FIRST_BAR_NOT_NEXT_5M_BAR")
            if any((right - left).total_seconds() != 300
                   for left, right in zip(stamps, stamps[1:])):
                raise ValueError("REPLAY_WINDOW_HAS_GAP_OR_SESSION_BREAK")
            ingested_stamps = [bar.ingested_ts for bar in trusted_bars]
            if any(right < left for left, right in zip(ingested_stamps, ingested_stamps[1:])):
                raise ValueError("REPLAY_INGEST_TIME_OUT_OF_ORDER")
            for row, stamp in zip(bars[:window_bars], stamps):
                volume_contract = validate_minute_volume_metadata({
                    "volume_source": row.get("volume_source"),
                    "volume_unit": row.get("volume_unit"),
                    "volume_mode": row.get("volume_mode"),
                    "volume_period": row.get("volume_period"),
                }, "5")
                if not volume_contract.get("trusted"):
                    raise ValueError("REPLAY_VOLUME_PROVENANCE_UNVERIFIED")
                if row.get("underlying_provider_contract_status") != "VERIFIED":
                    raise ValueError("REPLAY_UNDERLYING_PROVIDER_NOT_VERIFIED")
                if row.get("underlying_exchange_ts") != row.get("exchange_ts"):
                    raise ValueError("REPLAY_UNDERLYING_BAR_NOT_TIME_ALIGNED")
                if not row.get("underlying_provider_contract_version") or not row.get("underlying_provider_evidence_id"):
                    raise ValueError("REPLAY_UNDERLYING_PROVIDER_EVIDENCE_MISSING")
                if isinstance(row.get("underlying_change_pct"), bool) or not isinstance(
                    row.get("underlying_change_pct"), (int, float)
                ):
                    raise ValueError("REPLAY_UNDERLYING_CHANGE_MISSING")
            identity = CB5MState(
                strategy_id=task["strategy_id"],
                strategy_version=int(task["strategy_version"]),
                symbol=task["symbol"], scope_id=task["scope_id"],
            )
            trigger_ts = datetime.fromisoformat(
                task["trigger_exchange_ts"].replace("Z", "+00:00")
            )
            result = self._pipeline.append_window_evaluation(
                identity=identity, signal_id=task["signal_id"],
                pool_tier=task["pool_tier"], entry_price=float(task["entry_price"]),
                breakout_bar_low=float(task["breakout_bar_low"]),
                bars_after_trigger=bars, source_batch_id=task["source_batch_id"],
                trigger_exchange_ts=trigger_ts, window_bars=window_bars,
            )
            if not result["evaluation"]["completed"]:
                status = self._repository.reschedule(
                    task_id=task_id, worker_id=worker_id, fencing_token=token,
                    reason="REPLAY_WINDOW_INCOMPLETE_OR_MISSING_BARS",
                    retry_after_seconds=retry_after_seconds,
                    max_attempts=max_attempts, now_utc=now,
                )
                return {"status": status, "processed": False, "reason": "WINDOW_INCOMPLETE"}
            event_id = (
                f"evaluation:{task['signal_id']}:{task['window_bars']}bars:complete"
            )
            self._repository.complete(
                task_id=task_id, worker_id=worker_id, fencing_token=token,
                result_event_id=event_id, now_utc=now,
            )
            return {
                "status": "COMPLETED", "processed": True, "task_id": task_id,
                "result_event_id": event_id,
                "round_trip_executable": result.get("round_trip_executable", False),
            }
    def run_forever(
        self, *, worker_id: str, context_loader: Callable[[Mapping[str, Any]], Mapping[str, Any] | None],
        stop_event: Any, poll_interval_seconds: float = 2.0,
        lease_seconds: int = 30, retry_after_seconds: int = 30,
        max_attempts: int = 20,
    ) -> None:
        """Dedicated worker loop; claim/database failures are isolated from the caller."""
        if poll_interval_seconds <= 0:
            raise ValueError("poll_interval_seconds_must_be_positive")
        while not stop_event.is_set():
            try:
                result = self.run_once(
                    worker_id=worker_id, context_loader=context_loader,
                    lease_seconds=lease_seconds,
                    retry_after_seconds=retry_after_seconds,
                    max_attempts=max_attempts,
                )
                if result.get("status") == "IDLE":
                    stop_event.wait(poll_interval_seconds)
            except Exception:
                # A transient claim/read error must not terminate this worker thread.
                stop_event.wait(min(max(poll_interval_seconds, 1.0), 30.0))

        except Exception as exc:
            try:
                status = self._repository.reschedule(
                    task_id=task_id, worker_id=worker_id, fencing_token=token,
                    reason=f"{type(exc).__name__}:{exc}",
                    retry_after_seconds=retry_after_seconds,
                    max_attempts=max_attempts, now_utc=datetime.now(timezone.utc),
                )
            except ValueError:
                status = "LEASE_LOST"
            return {
                "status": status, "processed": False, "task_id": task_id,
                "reason": "REPLAY_EVALUATION_ERROR",
                "error": f"{type(exc).__name__}:{exc}"[:500],
            }


__all__ = ["CB5MReplayScheduler"]
