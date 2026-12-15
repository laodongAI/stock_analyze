"""Application query for a run's market-time and ledger-time event timeline."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping


class BacktestTimelineQueryService:
    def __init__(self, *, run_repository: Any, paper_account_repository: Any) -> None:
        self._runs = run_repository
        self._accounts = paper_account_repository

    @staticmethod
    def _sort_key(item: Mapping[str, Any]) -> tuple[datetime, str]:
        raw = str(item.get("event_at") or item.get("recorded_at") or "")
        try:
            stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            stamp = stamp.astimezone(timezone.utc)
        except (TypeError, ValueError):
            stamp = datetime.min.replace(tzinfo=timezone.utc)
        return stamp, str(item.get("event_id") or "")

    def get_timeline(self, run_id: str) -> dict[str, Any]:
        run = self._runs.get_run(run_id)
        events: list[dict[str, Any]] = []
        for item in self._runs.list_events(run_id):
            payload = item.get("payload") if isinstance(item.get("payload"), Mapping) else {}
            event_type = str(item.get("event_type") or "UNKNOWN")
            market_at = payload.get("bar_timestamp")
            if event_type in {
                "DECISION_EVIDENCE_RECORDED", "DECISION_EVALUATED",
                "MONITOR_POOL_MEMBERSHIP_OBSERVED", "BUY_BLOCKED",
            } and market_at:
                event_at, time_kind = market_at, "market_bar"
            else:
                event_at, time_kind = item.get("created_at"), "recorded_at"
            events.append({
                "event_id": item.get("event_id"), "source": "run",
                "event_type": event_type, "event_at": event_at,
                "event_time_kind": time_kind, "recorded_at": item.get("created_at"),
                "run_id": run_id, "snapshot_id": run.get("snapshot_id"),
                "payload": dict(payload),
            })
        if run.get("account_id"):
            for item in self._accounts.list_account_events(run["account_id"], run_id=run_id):
                payload = item.get("payload") if isinstance(item.get("payload"), Mapping) else {}
                event_type = str(item.get("event_type") or "UNKNOWN")
                if event_type == "FILL_RECORDED":
                    event_at, time_kind = payload.get("fill_timestamp") or item.get("created_at"), "market_fill"
                elif event_type == "ORDER_BAR_PROCESSED":
                    event_at, time_kind = payload.get("bar_timestamp") or item.get("created_at"), "market_bar"
                elif event_type == "ORDER_SUBMITTED":
                    event_at, time_kind = item.get("created_at"), "order_submitted_at"
                elif event_type == "ORDER_CANCELLED":
                    event_at, time_kind = item.get("created_at"), "cancelled_at"
                elif event_type == "ORDER_EXPIRED":
                    event_at, time_kind = item.get("created_at"), "expired_at"
                else:
                    event_at, time_kind = item.get("created_at"), "recorded_at"
                events.append({
                    "event_id": item.get("event_id"), "source": "paper_ledger",
                    "event_type": event_type, "event_at": event_at,
                    "event_time_kind": time_kind, "recorded_at": item.get("created_at"),
                    "signal_at": payload.get("signal_timestamp"),
                    "run_id": run_id, "snapshot_id": item.get("snapshot_id") or run.get("snapshot_id"),
                    "order_id": payload.get("order_id") or item.get("reference_id"),
                    "symbol": item.get("symbol") or payload.get("symbol"),
                    "side": item.get("side") or payload.get("side"),
                    "payload": dict(payload),
                })
        events.sort(key=self._sort_key)
        return {
            "ok": True, "run_id": run_id, "snapshot_id": run.get("snapshot_id"),
            "account_id": run.get("account_id"), "events": events,
            "time_semantics": {
                "market_bar": "策略决策/Bar 推进使用的行情时间",
                "market_fill": "成交所属的可执行 Bar 时间",
                "recorded_at": "事件写入持久化账本的服务器时间",
                "order_submitted_at": "订单成功写入账本的服务器时间",
                "cancelled_at": "撤单状态成功写入账本的服务器时间",
                "expired_at": "过期状态成功写入账本的服务器时间",
            },
        }
