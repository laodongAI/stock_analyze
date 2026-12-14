"""Persistence port for static convertible-bond profiles."""
from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class BondProfileRepository(Protocol):
    def upsert_bond_profiles(self, rows: list[dict]) -> None: ...
    def profile_stats(self) -> dict: ...


__all__ = ["BondProfileRepository"]
