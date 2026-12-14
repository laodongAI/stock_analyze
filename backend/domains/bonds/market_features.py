"""Pure market-derived bond features used by selection and monitoring."""
from __future__ import annotations

from collections.abc import Iterable


def calculate_price_velocity(
    history: Iterable[tuple[float, dict[str, float]]],
    code: str,
    minutes: float = 1,
) -> float | None:
    """Calculate percentage price change against the last snapshot at/before N minutes ago."""
    snapshots = list(history)
    if len(snapshots) < 2:
        return None
    now_timestamp, now_prices = snapshots[-1]
    if code not in now_prices:
        return None
    target = now_timestamp - float(minutes) * 60
    past = None
    for timestamp, prices in snapshots:
        if timestamp <= target and code in prices:
            past = prices[code]
    if past is None or past <= 0:
        return None
    current = now_prices[code]
    if current is None or current <= 0:
        return None
    return round((current / past - 1) * 100, 3)


__all__ = ["calculate_price_velocity"]
