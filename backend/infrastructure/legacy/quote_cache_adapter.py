"""Infrastructure adapter for the historical V1 TTL cache API."""
from __future__ import annotations

from typing import Any, Callable


class LegacyQuoteCacheAdapter:
    def __init__(self, store_module: Any) -> None:
        self._store = store_module

    def get(self, key: str) -> Any:
        return self._store.ttl_get(key)

    def put(self, key: str, value: Any, ttl_seconds: float) -> None:
        self._store.ttl_put(key, value, ttl_seconds)

    def age(self, key: str) -> float | None:
        return self._store.ttl_age(key)

    def get_or_build(self, key: str, ttl_seconds: float, builder: Callable[[], Any]) -> Any:
        return self._store.ttl(key, ttl_seconds, builder)

    def snapshot_age(self, key: str) -> float | None:
        return self._store.snapshot_age(key)

    def is_trading_time(self) -> bool:
        return bool(self._store.is_trading_time())


__all__ = ["LegacyQuoteCacheAdapter"]
