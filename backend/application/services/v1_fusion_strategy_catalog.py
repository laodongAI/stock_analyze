"""Application catalog queries and writes for legacy V1 fusion strategy versions."""
from __future__ import annotations

from typing import Any


class V1FusionStrategyCatalogService:
    def __init__(self, repository: Any) -> None:
        self._repository = repository

    def list_strategies(self, limit: int = 100):
        return self._repository.list_fusion_strategies(limit)

    def list_versions(self, limit: int = 500):
        return self._repository.list_fusion_strategy_versions(limit)

    def get(self, strategy_id: str, version: int | None = None):
        return self._repository.get_fusion_strategy(strategy_id, version)

    def save(self, strategy_id: str, name: str, description: str,
             config: dict, execution: dict):
        return self._repository.save_fusion_strategy(
            strategy_id, name, description, config, execution,
        )


__all__ = ["V1FusionStrategyCatalogService"]
