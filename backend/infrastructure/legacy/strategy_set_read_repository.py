"""Infrastructure adapter for the historical V1 strategy-set ledger."""
from __future__ import annotations

from typing import Any


class LegacyStrategySetReadRepository:
    def __init__(self, store_module: Any) -> None:
        self._store = store_module

    def __getattr__(self, name: str) -> Any:
        # All access remains behind this Infrastructure boundary. The adapter
        # intentionally exposes the stable read/write repository contract to
        # Application instead of importing stock_analysis from that layer.
        return getattr(self._store, name)


def legacy_strategy_set_evolution_status() -> dict[str, Any]:
    from stock_analysis import strategy_set_evolution
    return strategy_set_evolution.status()


__all__ = ["LegacyStrategySetReadRepository", "legacy_strategy_set_evolution_status"]
