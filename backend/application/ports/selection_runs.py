"""Port for durable combination-selection runs and point-in-time review records."""
from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class SelectionRunRepository(Protocol):
    def ensure_schema(self) -> None: ...
    def persist_run(
        self, run: dict, items: list[dict], selected_items: list[dict],
    ) -> dict: ...
    def get_pool(self, combination_id: str, version: int | None = None) -> dict: ...
    def get_run_for_review(self, combination_id: str, run_id: str): ...


__all__ = ["SelectionRunRepository"]
