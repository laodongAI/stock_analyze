"""Shared bounded retry executor for external market-data requests."""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any


def call_bounded(fn: Callable[[], Any], timeout: float = 30.0) -> Any:
    """Run a blocking provider call on a daemon thread with a hard caller timeout."""
    outcome: dict[str, Any] = {}

    def run() -> None:
        try:
            outcome["value"] = fn()
        except BaseException as exc:  # preserve provider exception identity
            outcome["error"] = exc

    worker = threading.Thread(target=run, daemon=True, name="fetch-bounded")
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        raise TimeoutError(
            f"数据源调用超过 {timeout:.0f}s 未返回，已放弃本次尝试"
        )
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("value")


class MarketDataRetryExecutor:
    """Injectable retry policy; provider throttling remains in source_guard."""

    def __init__(
        self,
        *,
        ensure_patch: Callable[[], None],
        before_request: Callable[..., Any],
        after_request: Callable[..., Any],
        source_unavailable_type: type[BaseException],
        scheduled_sources: tuple[str, ...],
        bounded_call: Callable[..., Any] = call_bounded,
        scheduler_provider: Callable[[], Any] | None = None,
        sleep: Callable[[float], Any] = time.sleep,
        logger: logging.Logger | None = None,
    ):
        self.ensure_patch = ensure_patch
        self.before_request = before_request
        self.after_request = after_request
        self.source_unavailable_type = source_unavailable_type
        self.scheduled_sources = scheduled_sources
        self.bounded_call = bounded_call
        self.scheduler_provider = scheduler_provider or self._get_scheduler
        self.sleep = sleep
        self.logger = logger or logging.getLogger(__name__)

    @staticmethod
    def _get_scheduler():
        from infrastructure.scheduler.eastmoney import SCHEDULER
        return SCHEDULER

    def call(
        self, fn: Callable[[], Any], tries: int = 3, wait: float = 2,
        source: str | None = None, priority: str = "normal",
    ) -> Any:
        self.ensure_patch()
        for index in range(tries):
            try:
                if source is not None:
                    self.before_request(source, priority)
                if source in self.scheduled_sources:
                    scheduler = self.scheduler_provider()

                    def scheduled_call():
                        with scheduler.request(source, priority):
                            return fn()

                    value = self.bounded_call(scheduled_call)
                else:
                    value = self.bounded_call(fn)
            except self.source_unavailable_type:
                raise
            except Exception as exc:
                if source is not None:
                    self.after_request(source, exc)
                if index == tries - 1:
                    self.logger.warning(
                        "数据源调用连续 %d 次失败，放弃：%s", tries, exc,
                    )
                    raise
                self.logger.debug(
                    "数据源调用第 %d 次失败，%.0fs 后重试：%s",
                    index + 1, wait * (index + 1), exc,
                )
                self.sleep(wait * (index + 1))
            else:
                if source is not None:
                    self.after_request(source)
                return value


__all__ = ["call_bounded", "MarketDataRetryExecutor"]
