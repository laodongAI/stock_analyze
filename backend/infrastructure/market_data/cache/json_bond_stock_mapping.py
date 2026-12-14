"""JSON persistence adapter for legacy convertible-bond stock mappings."""
from __future__ import annotations

import json
import os
from pathlib import Path


class JsonBondStockMappingRepository:
    def __init__(self, cache_dir: str):
        self.path = os.path.join(cache_dir, "bond_stock_map.json")
        self.cache_dir = cache_dir

    def _load_all(self) -> dict:
        if not os.path.exists(self.path):
            return {}
        with open(self.path, encoding="utf-8") as source:
            payload = json.load(source)
        return payload if isinstance(payload, dict) else {}

    def get(self, bond_code: str) -> dict | None:
        return self._load_all().get(bond_code)

    def save(self, bond_code: str, mapping: dict) -> None:
        payload = self._load_all()
        payload[bond_code] = mapping
        Path(self.cache_dir).mkdir(parents=True, exist_ok=True)
        temporary = self.path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as target:
            json.dump(payload, target, ensure_ascii=False, indent=1)
        os.replace(temporary, self.path)


__all__ = ["JsonBondStockMappingRepository"]
