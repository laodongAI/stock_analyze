"""Lease-aware Strategy V2 Paper worker runner.

The injected processor must invoke lease_guard immediately before any account
ledger mutation. Ledger adapters must additionally enforce the task idempotency
key inside their own BEGIN IMMEDIATE transaction; the preflight guard alone
cannot fence a side effect that races with lease expiry.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Mapping

from backend.strategy_v2.infrastructure.paper_worker_repository import (
    PaperWorkerConflict, PaperWorkerRepository,
)

LOGGER = logging.getLogger("strategy_v2.paper_worker")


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


__all__ = ["PaperWorker"]
