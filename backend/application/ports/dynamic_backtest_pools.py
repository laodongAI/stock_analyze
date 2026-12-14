"""Repository port for point-in-time dynamic backtest-pool workflows."""
from __future__ import annotations

from datetime import date
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class DynamicBacktestPoolRepository(Protocol):
    def save_rule(
        self, name: str, filters: dict, pool_id: str | None = None,
    ) -> dict: ...

    def get_rule(self, pool_id: str, connection: Any = None) -> dict | None: ...

    def list_rule_ids(self) -> list[str]: ...

    def load_candidates(
        self, day: date, connection: Any = None,
    ) -> list[tuple]: ...

    def save_snapshot(
        self, pool_id: str, day: str, codes: list[str],
        filters: dict, metrics: dict, connection: Any = None,
    ) -> str: ...


__all__ = ["DynamicBacktestPoolRepository"]
