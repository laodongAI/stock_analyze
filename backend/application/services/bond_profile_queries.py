"""Application read queries for point-in-time bond profile and event evidence."""
from __future__ import annotations

from typing import Any


class BondProfileQueryService:
    def __init__(self, repository: Any) -> None:
        self._repository = repository

    def industry_map(self) -> dict[str, str]:
        return self._repository.load_profile_industry_map()

    def as_of(self, code: str, as_of_date: str) -> dict[str, Any] | None:
        return self._repository.get_bond_profile_as_of(code, as_of_date)

    def history(self, code: str, limit: int = 100) -> list[dict[str, Any]]:
        return self._repository.get_bond_profile_history(code, limit)

    def events_as_of(self, code: str, as_of_date: str) -> list[dict[str, Any]]:
        return self._repository.get_bond_profile_events_as_of(code, as_of_date)


__all__ = ["BondProfileQueryService"]
