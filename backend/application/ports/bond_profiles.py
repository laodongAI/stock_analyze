"""Persistence port for static convertible-bond profiles."""
from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class BondProfileSource(Protocol):
    def fetch_page(self, page_number: int, page_size: int = 500) -> dict: ...


@runtime_checkable
class BondProfileRepository(Protocol):
    def upsert_bond_profiles(self, rows: list[dict]) -> None: ...
    def profile_stats(self) -> dict: ...
    def update_profile_industry(self, stock_code: str, industry: str) -> None: ...
    def upsert_industry_bulk(self, stock_industry: dict[str, str]) -> None: ...


__all__ = ["BondProfileSource", "BondProfileRepository"]
