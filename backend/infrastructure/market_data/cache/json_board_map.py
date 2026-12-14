"""JSON cache for EastMoney industry-board name/code mappings."""
from __future__ import annotations

import json
import os
from pathlib import Path


class JsonBoardMapCache:
    def __init__(self, cache_dir: str):
        self.path = os.path.join(cache_dir, "board_names.json")
        self.cache_dir = cache_dir

    def load(self) -> dict | None:
        if not os.path.exists(self.path):
            return None
        with open(self.path, encoding="utf-8") as source:
            payload = json.load(source)
        return payload if isinstance(payload, dict) else None

    def save(self, payload: dict) -> None:
        Path(self.cache_dir).mkdir(parents=True, exist_ok=True)
        temporary = self.path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as target:
            json.dump(payload, target, ensure_ascii=False)
        os.replace(temporary, self.path)


__all__ = ["JsonBoardMapCache"]
