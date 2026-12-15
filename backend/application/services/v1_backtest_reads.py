"""Application query service for V1 legacy backtest evidence."""
from __future__ import annotations

from typing import Any, Protocol


class V1BacktestReadRepository(Protocol):
    def paper_exit_summary(self, strategy_id: str) -> tuple[int, float]: ...
    def list_paper_fills(self, strategy_id: str, version: int, code: str,
                         start_utc: str, end_utc: str) -> list[tuple[Any, ...]]: ...
    def paper_exit_summary_for_code(self, strategy_id: str, version: int, code: str,
                                    start_utc: str, end_utc: str) -> tuple[float, int]: ...
    def list_paper_signals(self, strategy_id: str, version: int, code: str,
                           start_utc: str, end_utc: str) -> list[tuple[Any, ...]]: ...
    def list_approved_strategy_ids(self) -> list[str]: ...
    def get_bond_profile(self, code: str) -> tuple[Any, ...] | None: ...
    def get_bond_name(self, code: str) -> str | None: ...
    def get_paper_method_config(self, strategy_id: str, version: int) -> tuple[Any, ...] | None: ...


class V1BacktestReadService:
    def __init__(self, repository: V1BacktestReadRepository) -> None:
        self._repository = repository

    def __getattr__(self, name: str) -> Any:
        # Keep this service intentionally declarative: query semantics and SQL
        # stay in the repository; route-specific interpretation remains in use cases.
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._repository, name)


__all__ = ["V1BacktestReadService"]
