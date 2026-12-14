"""Ports for resolving a convertible bond to its underlying stock."""
from __future__ import annotations

from typing import Protocol


class BondStockMappingRepository(Protocol):
    def get(self, bond_code: str) -> dict | None: ...
    def save(self, bond_code: str, mapping: dict) -> None: ...


class BondStockMappingSource(Protocol):
    def fetch_mapping(self, bond_code: str) -> dict: ...


__all__ = ["BondStockMappingRepository", "BondStockMappingSource"]
