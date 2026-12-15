"""Application query service for V1 alert history."""
from __future__ import annotations

from typing import Any, Protocol


class AlertHistoryRepository(Protocol):
    def list_recent(self, *, code: str = "", limit: int = 100) -> list[dict[str, Any]]: ...


class AlertHistoryQueryService:
    def __init__(self, repository: AlertHistoryRepository) -> None:
        self._repository = repository

    def execute(self, *, code: str = "", limit: int = 100) -> dict[str, Any]:
        return {"ok": True, "items": self._repository.list_recent(
            code=code, limit=max(1, min(int(limit), 500)),
        )}


__all__ = ["AlertHistoryQueryService", "AlertHistoryRepository"]
