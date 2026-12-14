"""Application use case for cached convertible-bond to stock mapping."""
from __future__ import annotations

from application.ports.bond_stock_mapping import (
    BondStockMappingRepository,
    BondStockMappingSource,
)


class BondStockMappingService:
    def __init__(
        self,
        repository: BondStockMappingRepository,
        provider: BondStockMappingSource,
    ):
        self.repository = repository
        self.provider = provider

    def get(self, bond_code: str) -> dict:
        cached = self.repository.get(bond_code)
        if cached is not None:
            return cached
        mapping = self.provider.fetch_mapping(bond_code)
        self.repository.save(bond_code, mapping)
        return mapping


__all__ = ["BondStockMappingService"]
