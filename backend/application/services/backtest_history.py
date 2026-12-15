"""Application service for legacy V1 backtest history."""
from __future__ import annotations

from typing import Any, Protocol


class BacktestHistoryRepository(Protocol):
    def save(self, **values: Any) -> None: ...
    def list_recent(self, limit: int = 50) -> list[dict[str, Any]]: ...
    def get(self, run_id: int) -> dict[str, Any] | None: ...


class BacktestHistoryService:
    def __init__(self, repository: BacktestHistoryRepository) -> None:
        self._repository = repository

    def record(self, kind: str, codes: str, period: str, metrics: dict[str, Any],
               strategy: str | None = None, detail: dict[str, Any] | None = None) -> None:
        self._repository.save(
            kind=kind, codes=codes, period=period, metrics=metrics or {},
            strategy=strategy, detail=detail,
        )

    def list_recent(self, limit: int = 50) -> list[dict[str, Any]]:
        return self._repository.list_recent(max(1, min(int(limit), 200)))

    def get(self, run_id: int) -> dict[str, Any] | None:
        return self._repository.get(int(run_id))


__all__ = ["BacktestHistoryService", "BacktestHistoryRepository"]
