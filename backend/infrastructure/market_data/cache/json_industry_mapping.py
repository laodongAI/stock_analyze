"""JSON adapter for the legacy local security-industry mapping cache."""
from __future__ import annotations

import json
import os
from pathlib import Path


class JsonIndustryMappingRepository:
    def __init__(self, cache_dir: str):
        self.cache_dir = cache_dir

    @property
    def path(self) -> str:
        return os.path.join(self.cache_dir, "stock_industry.json")

    def load_mapping(self) -> dict[str, str]:
        if not os.path.exists(self.path):
            return {}
        with open(self.path, encoding="utf-8") as source:
            payload = json.load(source)
        if not isinstance(payload, dict):
            return {}
        return {
            str(code): str(industry)
            for code, industry in payload.items()
            if code and industry
        }

    def save_mapping(self, mapping: dict[str, str]) -> None:
        Path(self.cache_dir).mkdir(parents=True, exist_ok=True)
        temporary = self.path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as target:
            json.dump(mapping, target, ensure_ascii=False, indent=1)
        os.replace(temporary, self.path)


__all__ = ["JsonIndustryMappingRepository"]
