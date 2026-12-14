"""JSON adapter for the legacy local security-industry mapping cache."""
from __future__ import annotations

import json
import os


class JsonIndustryMappingRepository:
    def __init__(self, cache_dir: str):
        self.cache_dir = cache_dir

    def load_mapping(self) -> dict[str, str]:
        path = os.path.join(self.cache_dir, "stock_industry.json")
        if not os.path.exists(path):
            return {}
        with open(path, encoding="utf-8") as source:
            payload = json.load(source)
        if not isinstance(payload, dict):
            return {}
        return {
            str(code): str(industry)
            for code, industry in payload.items()
            if code and industry
        }


__all__ = ["JsonIndustryMappingRepository"]
