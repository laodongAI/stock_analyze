"""Application cache policy for chart responses (fresh, stale-while-revalidate, cold)."""
from __future__ import annotations

import threading
from typing import Any, Callable


class QuoteResponseCacheService:
    def __init__(self, cache: Any, *, logger: Any = None) -> None:
        self._cache = cache
        self._logger = logger
        self._refresh_lock = threading.Lock()
        self._refreshing: set[str] = set()

    def snapshot_age(self, key: str) -> float | None:
        return self._cache.snapshot_age(key)

    def is_trading_time(self) -> bool:
        return self._cache.is_trading_time()

    def get(self, key: str) -> Any:
        return self._cache.get(key)

    def put(self, key: str, value: Any, ttl_seconds: float) -> None:
        self._cache.put(key, value, ttl_seconds)

    def age(self, key: str) -> float | None:
        return self._cache.age(key)

    def get_or_build(self, key: str, ttl_seconds: float, builder: Callable[[], Any]) -> Any:
        return self._cache.get_or_build(key, ttl_seconds, builder)

    def _schedule_refresh(self, key: str, builder: Callable[[], Any], ttl_seconds: float) -> None:
        with self._refresh_lock:
            if key in self._refreshing:
                return
            self._refreshing.add(key)

        def refresh() -> None:
            try:
                self._cache.put(key, builder(), ttl_seconds)
            except Exception as exc:
                if self._logger is not None:
                    self._logger.debug("行情响应缓存后台刷新失败 key=%s: %s", key, exc)
            finally:
                with self._refresh_lock:
                    self._refreshing.discard(key)

        threading.Thread(
            target=refresh, daemon=True, name=f"quote-cache-refresh-{key[:32]}",
        ).start()

    def get_or_build_stale_while_revalidate(
        self, key: str, builder: Callable[[], Any], *,
        fresh_ttl_seconds: float, stale_limit_seconds: float,
    ) -> Any:
        trading = self.is_trading_time()
        cached = self._cache.get(key)
        if cached is not None:
            age = self._cache.age(key) or 0.0
            if not trading or age <= stale_limit_seconds:
                if trading and age > fresh_ttl_seconds:
                    self._schedule_refresh(key, builder, fresh_ttl_seconds)
                return cached
        response = builder()
        self._cache.put(key, response, fresh_ttl_seconds if trading else 600)
        return response


__all__ = ["QuoteResponseCacheService"]
