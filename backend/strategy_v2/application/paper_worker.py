"""Lease-aware Strategy V2 Paper worker runner.

The injected processor must invoke lease_guard immediately before any account
ledger mutation. Ledger adapters must additionally enforce the task idempotency
key inside their own BEGIN IMMEDIATE transaction; the preflight guard alone
cannot fence a side effect that races with lease expiry.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime
from typing import Any, Callable, Mapping

from backend.strategy_v2.application.execution_model import ExecutionBar

from backend.strategy_v2.infrastructure.paper_worker_repository import (
    PaperWorkerConflict, PaperWorkerRepository,
)

LOGGER = logging.getLogger("strategy_v2.paper_worker")


class StrategyV2PaperTaskProcessor:
    """Resolve immutable strategy suite versions and execute one durable Paper task.

    Task payload contract:
      bar: completed ExecutionBar fields (timestamp may be ISO-8601 text)
      strategy expressions are never accepted from the queue payload; they are
      resolved from the immutable approved suite snapshot and versioned assets.
    """

    def __init__(self, *, decision_service: Any,
                 suite_repository: Any, strategy_repository: Any) -> None:
        self.decision_service = decision_service
        self.suite_repository = suite_repository
        self.strategy_repository = strategy_repository

    @staticmethod
    def _timestamp(value: Any) -> datetime:
        result = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if result.tzinfo is None or result.utcoffset() is None:
            raise ValueError("Paper worker Bar timestamp must be timezone-aware")
        return result

    def __call__(self, task: Mapping[str, Any], *, lease_guard: Callable[[], None]) -> Mapping[str, Any]:
        identity = task
        payload = task.get("payload")
        if not isinstance(payload, Mapping):
            raise ValueError("Paper worker task payload must be an object")
        bar_payload = payload.get("bar")
        if not isinstance(bar_payload, Mapping):
            raise ValueError("Paper worker task requires completed Bar payload")
        timestamp = self._timestamp(identity.get("bar_timestamp"))
        bar_fields = dict(bar_payload)
        bar_fields["timestamp"] = self._timestamp(bar_fields.get("timestamp", timestamp))
        if bar_fields["timestamp"] != timestamp:
            raise ValueError("Paper worker payload Bar timestamp differs from task identity")
        completed_bar = ExecutionBar(**bar_fields)
        if completed_bar.is_closed is not True:
            raise ValueError("Paper worker only accepts completed Bars")

        suite = self.suite_repository.get_snapshot(str(identity["strategy_snapshot_id"]))
        if suite.get("snapshot_type") != "approved" or not suite.get("approval_id"):
            raise ValueError("Paper worker requires an approved immutable strategy suite snapshot")
        bindings = suite.get("bindings")
        if not isinstance(bindings, Mapping) or set(bindings) != {"selection", "buy", "sell", "risk"}:
            raise ValueError("Paper suite snapshot does not contain all four strategy bindings")
        expressions: dict[str, Mapping[str, Any]] = {}
        for strategy_type in ("selection", "buy", "sell", "risk"):
            ref = bindings[strategy_type]
            if not isinstance(ref, Mapping):
                raise ValueError("Paper suite binding is malformed: " + strategy_type)
            version = self.strategy_repository.get_version(
                str(ref.get("asset_id") or ""), int(ref.get("version") or 0),
            )
            if version.get("content_hash") != ref.get("content_hash"):
                raise ValueError("Paper strategy version hash differs from approved suite snapshot")
            expression = version.get("expression")
            if not isinstance(expression, Mapping):
                raise ValueError("Paper strategy expression is unavailable: " + strategy_type)
            expressions[strategy_type] = expression

        lease_guard()
        fence = {
            "task_id": str(identity["task_id"]),
            "worker_id": str(identity["lease_owner"]),
            "fencing_token": int(identity["fencing_token"]),
        }
        outcome = self.decision_service.process_completed_bar(
            bond_code=str(identity["symbol"]),
            bar_timestamp=timestamp,
            completed_bar=completed_bar,
            run_id=str(identity["run_id"]),
            strategy_snapshot_id=str(identity["strategy_snapshot_id"]),
            market_snapshot_id=str(identity["market_snapshot_id"]),
            account_id=str(identity["account_id"]),
            strategy_expressions=expressions,
            candidate_snapshot_id=payload.get("candidate_snapshot_id"),
            participation_rate=float(payload.get("participation_rate", 0.05)),
            slippage_bps=float(payload.get("slippage_bps", 5.0)),
            fee_rate=float(payload.get("fee_rate", 0.0005)),
            max_wait_bars=int(payload.get("max_wait_bars", 3)),
            lease_guard=lease_guard,
            worker_fence=fence,
        )
        result = outcome.execution_result
        decision = getattr(result, "decision", None)
        order = getattr(result, "order", None)
        execution = getattr(result, "execution", None)
        return {
            "status": "succeeded",
            "decision_signal": getattr(getattr(decision, "signal", None), "value", None),
            "decision_reason_code": getattr(decision, "reason_code", None),
            "order_id": order.get("order_id") if isinstance(order, Mapping) else None,
            "order_status": order.get("status") if isinstance(order, Mapping) else None,
            "execution_status": getattr(getattr(execution, "status", None), "value", None),
            "candidate_snapshot_attached": outcome.candidate_snapshot_attached,
            "context_provenance": dict(outcome.context_provenance),
        }


class PaperWorker:
    def __init__(self, *, repository: PaperWorkerRepository,
                 processor: Callable[..., Mapping[str, Any]],
                 worker_id: str, lease_seconds: int = 30) -> None:
        if not worker_id or not callable(processor):
            raise ValueError("paper worker id and processor are required")
        if not 5 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 5 and 3600")
        self.repository = repository
        self.processor = processor
        self.worker_id = worker_id
        self.lease_seconds = lease_seconds

    def process_one(self) -> bool:
        task = self.repository.claim_next(
            worker_id=self.worker_id, lease_seconds=self.lease_seconds,
        )
        if task is None:
            return False
        task_id = task["task_id"]
        token = int(task["fencing_token"])
        stopped = threading.Event()
        lost = threading.Event()
        interval = max(1.0, min(10.0, self.lease_seconds / 3.0))

        def lease_guard() -> None:
            if lost.is_set():
                raise PaperWorkerConflict("Paper worker lost its lease")
            self.repository.assert_lease(
                task_id, worker_id=self.worker_id, fencing_token=token,
            )

        def heartbeat_loop() -> None:
            while not stopped.wait(interval):
                try:
                    self.repository.heartbeat(
                        task_id, worker_id=self.worker_id,
                        fencing_token=token, lease_seconds=self.lease_seconds,
                    )
                except Exception:
                    lost.set()
                    LOGGER.exception("Paper worker lease heartbeat failed: %s", task_id)
                    return

        heartbeat = threading.Thread(
            target=heartbeat_loop, name="paper-heartbeat-" + task_id, daemon=True,
        )
        heartbeat.start()
        try:
            lease_guard()
            result = self.processor(task, lease_guard=lease_guard)
            lease_guard()
            outcome = dict(result or {})
            status = outcome.get("status", "succeeded")
            if status not in {"succeeded", "blocked", "failed"}:
                raise ValueError("Paper processor returned an invalid terminal status")
            self.repository.finish(
                task_id, worker_id=self.worker_id, fencing_token=token,
                status=status, result=outcome,
            )
        except PaperWorkerConflict:
            # A stale worker must not acknowledge, retry, or overwrite a task
            # reclaimed under a newer fencing token.
            LOGGER.warning("Paper task %s stopped after lease loss", task_id)
        except Exception as exc:
            try:
                self.repository.finish(
                    task_id, worker_id=self.worker_id, fencing_token=token,
                    status="failed", error_message=str(exc),
                    result={"error_type": type(exc).__name__},
                )
            except PaperWorkerConflict:
                LOGGER.warning("Paper task %s lease changed before failure ack", task_id)
            LOGGER.exception("Paper task %s failed", task_id)
        finally:
            stopped.set()
            heartbeat.join(timeout=2)
        return True

    def run_forever(self, *, poll_seconds: float = 1.0,
                    stop_event: threading.Event | None = None) -> None:
        if poll_seconds < 0.1:
            raise ValueError("poll_seconds must be >= 0.1")
        stop = stop_event or threading.Event()
        while not stop.is_set():
            if not self.process_one():
                stop.wait(poll_seconds)


__all__ = ["PaperWorker", "StrategyV2PaperTaskProcessor"]
