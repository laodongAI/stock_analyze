"""Application runtime for the fusion paper-trading worker.

The runtime owns worker lifecycle and orchestration only. Domain decisions,
order matching, persistence and reporting are injected as use-case callbacks;
the compatibility module remains responsible for wiring legacy implementations.
"""
from __future__ import annotations

import threading
from datetime import datetime
from typing import Any, Callable


class FusionPaperRuntime:
    """Restartable single-worker runtime with explicit orchestration ports."""

    def __init__(
        self,
        *,
        scan: Callable[[], dict],
        exits: Callable[[], dict],
        match_orders: Callable[[], dict],
        match_manual_orders: Callable[[], dict],
        evaluate_degradation: Callable[[], dict],
        market_gate: Callable[[], dict],
        exchange_now: Callable[[], datetime],
        is_trading_day: Callable[[Any], bool],
        is_trading_time: Callable[[], bool],
        generate_daily_report: Callable[[Any], Any],
        record_equity_snapshots: Callable[[], Any],
        interval_seconds: int = 15,
        logger: Any = None,
        wall_clock: Callable[[], datetime] = datetime.now,
    ) -> None:
        self._scan = scan
        self._exits = exits
        self._match_orders = match_orders
        self._match_manual_orders = match_manual_orders
        self._evaluate_degradation = evaluate_degradation
        self._market_gate = market_gate
        self._exchange_now = exchange_now
        self._is_trading_day = is_trading_day
        self._is_trading_time = is_trading_time
        self._generate_daily_report = generate_daily_report
        self._record_equity_snapshots = record_equity_snapshots
        self.interval_seconds = max(5, int(interval_seconds))
        self._logger = logger
        self._wall_clock = wall_clock
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_scan_at: str | None = None
        self.last_result: dict | None = None
        self.last_error: str | None = None
        self.last_market_gate: dict | None = None
        self.last_equity_snapshot_at: datetime | None = None

    def start(self) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop_event = threading.Event()
            self._thread = threading.Thread(
                target=self._loop, daemon=True, name="fusion-paper-engine"
            )
            self._thread.start()
            return True

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                current_exchange = self._exchange_now()
                if (
                    self._is_trading_day(current_exchange.date())
                    and (current_exchange.hour, current_exchange.minute) >= (15, 5)
                ):
                    self._generate_daily_report(current_exchange.date())
                if self._is_trading_time():
                    scan_result = self._scan()
                    self.last_market_gate = (
                        scan_result.get("growth_index_gate")
                        or scan_result.get("market_gate")
                        or self._market_gate()
                    )
                    exit_result = self._exits()
                    match_result = self._match_orders()
                    manual_match_result = self._match_manual_orders()
                    degradation_result = self._evaluate_degradation()
                    equity_snapshot_result = None
                    if (
                        self.last_equity_snapshot_at is None
                        or (current_exchange - self.last_equity_snapshot_at).total_seconds() >= 60
                    ):
                        equity_snapshot_result = self._record_equity_snapshots()
                        self.last_equity_snapshot_at = current_exchange
                    self.last_result = {
                        "scan": scan_result,
                        "exits": exit_result,
                        "match": match_result,
                        "manual_match": manual_match_result,
                        "degradation": degradation_result,
                        "equity_snapshot": equity_snapshot_result,
                    }
                    self.last_scan_at = self._wall_clock().isoformat(timespec="seconds")
                    self.last_error = None
            except Exception as exc:
                self.last_error = str(exc)[:300]
                if self._logger is not None:
                    self._logger.exception("融合策略模拟扫描服务异常")
            self._stop_event.wait(self.interval_seconds)

    def stop(self, timeout: float = 10.0) -> bool:
        self._stop_event.set()
        thread = self._thread
        if thread is None:
            return True
        thread.join(max(0.0, float(timeout)))
        stopped = not thread.is_alive()
        if stopped:
            with self._lock:
                self._thread = None
        return stopped

    def status(self) -> dict:
        thread = self._thread
        return {
            "running": bool(thread and thread.is_alive()),
            "last_scan_at": self.last_scan_at,
            "last_result": self.last_result,
            "last_error": self.last_error,
            "growth_index_gate": self.last_market_gate,
            "interval_seconds": self.interval_seconds,
        }


__all__ = ["FusionPaperRuntime"]
