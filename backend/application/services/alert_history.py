"""Application query service for V1 alert history."""
from __future__ import annotations

from typing import Any, Protocol


class AlertHistoryRepository(Protocol):
    def list_recent(self, *, code: str = "", limit: int = 100) -> list[dict[str, Any]]: ...

    def get_snapshot(self, *, alert_id: int) -> dict[str, Any] | None: ...


class AlertHistoryQueryService:
    def __init__(self, repository: AlertHistoryRepository) -> None:
        self._repository = repository

    def execute(self, *, code: str = "", limit: int = 100) -> dict[str, Any]:
        return {"ok": True, "items": self._repository.list_recent(
            code=code, limit=max(1, min(int(limit), 500)),
        )}

    def get_snapshot(self, *, alert_id: int) -> dict[str, Any] | None:
        getter = getattr(self._repository, "get_snapshot", None)
        return getter(alert_id=alert_id) if callable(getter) else None


__all__ = ["AlertHistoryQueryService", "AlertHistoryRepository"]
