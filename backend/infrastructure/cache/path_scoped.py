"""Cache policies that must not leak values across database identities."""
from __future__ import annotations


def is_path_scoped_cache_fresh(
    cache: tuple[float, object] | None,
    cache_path: str | None,
    requested_path: str,
    *,
    now: float,
    ttl_seconds: float,
) -> bool:
    """Return whether a timestamped cache entry belongs to this path and is fresh.

    A cached value may legitimately be empty/false, so freshness depends on the
    entry itself rather than truthiness of its payload.
    """
    if cache is None or cache_path != requested_path:
        return False
    cached_at = cache[0]
    return 0 <= now - cached_at < ttl_seconds
