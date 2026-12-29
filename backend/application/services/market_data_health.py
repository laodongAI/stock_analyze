"""Read-only in-process health snapshots and bounded diagnostics for market-data inputs.

This registry deliberately does not create tables. Durable event history can be
added only after the database contract gate is approved.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta, timezone
import re
import threading
import time
from uuid import uuid4


_COMPONENTS = {
    "index_399006_15m": "创业板指数 15 分钟行情",
    "index_399006_daily": "创业板指数日线行情",
    "market_tick": "全市场实时行情同步",
}
_ACCOUNT_RE = re.compile(r"(?i)(account|账号|账户)[=:：\s]*(\d{2})\d{2,16}(\d{2})")
_SECRET_RE = re.compile(r"(?i)(password|passwd|pwd|密码|token|secret)[=:：\s]+\S+")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize(value, max_length: int = 500) -> str:
    text = str(value or "")
    text = _ACCOUNT_RE.sub(r"\1\2****\3", text)
    text = _SECRET_RE.sub(r"\1=***", text)
    return text[:max_length]


class MarketDataHealthRegistry:
    """Thread-safe, bounded process-local state and diagnostic event registry."""

    def __init__(self, event_limit: int = 1000):
        self._lock = threading.RLock()
        self._events = deque(maxlen=max(100, int(event_limit)))
        self._states = {
            key: {
                "component_id": key, "display_name": label, "status": "UNKNOWN",
                "provider_id": None, "active_source": None, "last_attempt_at": None,
                "last_success_at": None, "last_bar_timestamp": None,
                "last_received_at": None, "source_revision": None, "freshness_age_ms": None, "latency_ms": None,
                "consecutive_failures": 0, "fallback_used": False,
                "quality_status": "unknown", "reason_codes": ["NOT_YET_OBSERVED"],
                "last_error": None, "updated_at": None,
            }
            for key, label in _COMPONENTS.items()
        }

    def record_attempt(
        self, component_id: str, *, provider_id: str | None, success: bool,
        started_at: float, bar_timestamp=None, received_at: str | None = None,
        fallback_used: bool | None = None, quality_status: str = "unknown",
        error: BaseException | str | None = None, correlation_id: str | None = None,
        source_revision: str | None = None,
    ) -> str:
        if component_id not in self._states:
            raise ValueError(f"unknown market-data health component: {component_id}")
        correlation_id = correlation_id or uuid4().hex
        now = _now()
        latency = max(0.0, (time.monotonic() - started_at) * 1000.0)
        error_text = _sanitize(error) if error is not None else None
        with self._lock:
            state = self._states[component_id]
            state["last_attempt_at"] = now
            state["updated_at"] = now
            state["provider_id"] = provider_id
            state["active_source"] = provider_id if success else state["active_source"]
            state["latency_ms"] = round(latency, 2)
            state["fallback_used"] = None if fallback_used is None else bool(fallback_used)
            state["quality_status"] = quality_status
            state["last_error"] = error_text
            if bar_timestamp is not None:
                state["last_bar_timestamp"] = str(bar_timestamp)
            if received_at is not None:
                state["last_received_at"] = received_at
            if source_revision is not None:
                state["source_revision"] = source_revision
            if success:
                state["last_success_at"] = now
                if received_at is None:
                    state["last_received_at"] = now
                state["consecutive_failures"] = 0
                if fallback_used or quality_status != "complete":
                    state["status"] = "DEGRADED"
                    state["reason_codes"] = (
                        ["FALLBACK_PROVIDER"] if fallback_used else []
                    ) + (["BAR_COMPLETION_OR_QUALITY_UNVERIFIED"] if quality_status != "complete" else [])
                else:
                    state["status"] = "HEALTHY"
                    state["reason_codes"] = []
                state["last_error"] = None
            else:
                state["consecutive_failures"] += 1
                state["status"] = "FAILED"
                state["reason_codes"] = ["PROVIDER_ATTEMPT_FAILED"]
            self._events.append({
                "event_id": uuid4().hex, "component_id": component_id,
                "occurred_at": now, "level": ("WARNING" if fallback_used else "INFO") if success else "ERROR",
                "success": bool(success), "provider_id": provider_id,
                "fallback_used": None if fallback_used is None else bool(fallback_used), "latency_ms": round(latency, 2),
                "bar_timestamp": str(bar_timestamp) if bar_timestamp is not None else None,
                "source_revision": source_revision,
                "error_code": type(error).__name__ if isinstance(error, BaseException) else ("PROVIDER_ERROR" if error else None),
                "exception_type": type(error).__name__ if isinstance(error, BaseException) else None,
                "sanitized_message": error_text, "correlation_id": correlation_id,
            })
        return correlation_id

    def set_runtime_state(
        self, component_id: str, *, running: bool, last_success_at=None,
        last_bar_timestamp=None, error=None, provider_id=None,
    ) -> None:
        if component_id not in self._states:
            return
        with self._lock:
            state = self._states[component_id]
            now = _now()
            state["updated_at"] = now
            if provider_id:
                state["provider_id"] = provider_id
            if last_success_at:
                stamp = str(last_success_at)
                try:
                    parsed = datetime.fromisoformat(stamp)
                    if parsed.tzinfo is None:
                        stamp = parsed.replace(tzinfo=timezone(timedelta(hours=8))).isoformat()
                except ValueError:
                    pass
                state["last_success_at"] = stamp
                # Runtime sync/persistence timestamps are not exchange event or
                # completed-bar timestamps. Only set this field when a caller
                # supplies an independently verified bar timestamp.
                if last_bar_timestamp is not None:
                    state["last_bar_timestamp"] = str(last_bar_timestamp)
                state["last_received_at"] = stamp
            if error:
                state["status"] = "FAILED"
                state["last_error"] = _sanitize(error)
                state["reason_codes"] = ["WORKER_OR_SYNC_ERROR"]
            elif not running:
                state["status"] = "FAILED"
                state["last_error"] = "同步 Worker 未运行"
                state["reason_codes"] = ["WORKER_NOT_RUNNING"]
            elif not state["last_success_at"]:
                state["status"] = "UNKNOWN"
                state["reason_codes"] = ["NO_SUCCESSFUL_SYNC_RECORDED"]
            elif state["quality_status"] != "complete":
                state["status"] = "DEGRADED"
                state["reason_codes"] = ["TICK_TIMESTAMP_OR_SOURCE_QUALITY_UNVERIFIED"]

    def snapshot(self) -> dict:
        with self._lock:
            components = []
            for value in self._states.values():
                item = dict(value)
                if item["last_success_at"]:
                    try:
                        stamp = datetime.fromisoformat(item["last_success_at"])
                        item["freshness_age_ms"] = max(
                            0, int((datetime.now(timezone.utc) - stamp).total_seconds() * 1000)
                        )
                    except (TypeError, ValueError):
                        item["freshness_age_ms"] = None
                components.append(item)
            priority = {"FAILED": 4, "UNKNOWN": 3, "DEGRADED": 2, "HEALTHY": 1}
            overall = max(components, key=lambda x: priority[x["status"]])["status"] if components else "UNKNOWN"
            if overall == "HEALTHY" and any(c["quality_status"] != "complete" for c in components):
                overall = "DEGRADED"
            return {
                "health_snapshot_id": uuid4().hex, "observed_at": _now(),
                "overall_status": overall, "components": components,
                "risk_impact": {
                    "entry_blocked": any(c["status"] != "HEALTHY" for c in components),
                    "affected_timeframes": ["15m", "daily", "realtime_tick"],
                    "reason_codes": sorted({r for c in components for r in c["reason_codes"]}),
                },
            }

    def diagnostics(self, component_id: str, *, limit: int = 50, offset: int = 0) -> dict:
        if component_id not in self._states:
            raise ValueError("unknown market-data health component")
        limit = max(1, min(int(limit), 100))
        offset = max(0, int(offset))
        with self._lock:
            events = [dict(e) for e in reversed(self._events) if e["component_id"] == component_id]
            return {
                "component_id": component_id, "limit": limit, "offset": offset,
                "total": len(events), "items": events[offset:offset + limit],
                "current": dict(self._states[component_id]),
            }


market_data_health = MarketDataHealthRegistry()


__all__ = ["MarketDataHealthRegistry", "market_data_health"]
