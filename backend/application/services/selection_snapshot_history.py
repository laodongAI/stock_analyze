"""Application service for immutable point-in-time selection snapshots."""
from __future__ import annotations

from typing import Any


class SelectionSnapshotHistoryService:
    def __init__(self, repository: Any) -> None:
        self._repository = repository

    def save(self, *, snapshot_date: str, profile: str, capture_phase: str,
             captured_at: str, source_as_of: str | None,
             macro: dict, weights: dict, rows: list) -> bool:
        return self._repository.save_selection_snapshot(
            snapshot_date, profile, capture_phase, captured_at, source_as_of,
            macro, weights, rows,
        )

    def list(self, *, start_date: str | None = None, end_date: str | None = None,
             profile: str | None = None, limit: int = 100) -> list[dict]:
        return self._repository.list_selection_snapshots(
            start_date, end_date, profile, limit,
        )


__all__ = ["SelectionSnapshotHistoryService"]
