"""CSV-backed daily history cache retained for V1 compatibility."""
from __future__ import annotations

import os
from pathlib import Path

import pandas as pd


class CsvDailyHistoryCache:
    def __init__(self, cache_dir: str):
        self.cache_dir = cache_dir

    def _path(self, namespace: str, parts: tuple[str, ...]) -> str:
        name = "_".join((namespace, *map(str, parts))) + ".csv"
        return os.path.join(self.cache_dir, name)

    def load(self, namespace: str, *parts: str) -> pd.DataFrame | None:
        path = self._path(namespace, parts)
        if not os.path.exists(path):
            return None
        return pd.read_csv(path, parse_dates=["date"])

    def save(
        self, namespace: str, frame: pd.DataFrame, *parts: str,
    ) -> None:
        Path(self.cache_dir).mkdir(parents=True, exist_ok=True)
        frame.to_csv(self._path(namespace, parts), index=False)


__all__ = ["CsvDailyHistoryCache"]
