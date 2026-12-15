"""Application use case for installing built-in V1 strategy-set presets.

The preset catalogue is immutable Domain data. This use case owns the
idempotent initialization workflow and depends on a repository port only.
"""
from __future__ import annotations

from typing import Any, Protocol


class StrategySetPresetRepository(Protocol):
    def get_version(self, strategy_id: str, version: int | None = None) -> dict[str, Any] | None: ...
    def save_version(self, strategy_set: Any, *, actor: str, reason: str,
                     change_summary: list | None = None) -> dict[str, Any]: ...
    def get_run_config(self, strategy_id: str, version: int) -> dict[str, Any]: ...
    def set_run_config(self, strategy_id: str, version: int, *,
                       paper_enabled: bool | None = None, is_active: bool | None = None,
                       updated_by: str = "") -> dict[str, Any]: ...
    def ensure_run_config(self, strategy_id: str, version: int) -> None: ...


def initialize_builtin_strategy_set_presets(
    repository: StrategySetPresetRepository,
    presets: tuple[Any, ...],
) -> dict[str, Any]:
    """Idempotently persist built-in v1 definitions without resetting operator edits."""
    created: list[str] = []
    versions: list[dict[str, Any] | None] = []
    for item in presets:
        if repository.get_version(item.strategy_id, 1) is None:
            repository.save_version(
                item, actor="preset", reason="内置预设首版", change_summary=[],
            )
            created.append(item.strategy_id)
        config = repository.get_run_config(item.strategy_id, 1)
        if config.get("updated_at") is None:
            repository.set_run_config(
                item.strategy_id, 1, paper_enabled=True, is_active=True,
                updated_by="preset",
            )
        else:
            repository.ensure_run_config(item.strategy_id, 1)
        versions.append(repository.get_version(item.strategy_id, 1))
    return {"created": created, "versions": versions}


__all__ = ["StrategySetPresetRepository", "initialize_builtin_strategy_set_presets"]
