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
    def __init__(self, repository: V1BacktestReadRepository, market_bars: Any = None) -> None:
        self._repository = repository
        self._market_bars = market_bars

    def paper_exit_summary(self, strategy_id: str) -> tuple[int, float]:
        return self._repository.paper_exit_summary(strategy_id)

    def list_paper_fills(self, strategy_id: str, version: int, code: str,
                         start_utc: str, end_utc: str) -> list[tuple[Any, ...]]:
        return self._repository.list_paper_fills(strategy_id, version, code, start_utc, end_utc)

    def paper_exit_summary_for_code(self, strategy_id: str, version: int, code: str,
                                    start_utc: str, end_utc: str) -> tuple[float, int]:
        return self._repository.paper_exit_summary_for_code(
            strategy_id, version, code, start_utc, end_utc,
        )

    def list_paper_signals(self, strategy_id: str, version: int, code: str,
                           start_utc: str, end_utc: str) -> list[tuple[Any, ...]]:
        return self._repository.list_paper_signals(
            strategy_id, version, code, start_utc, end_utc,
        )

    def list_approved_strategy_ids(self) -> list[str]:
        return self._repository.list_approved_strategy_ids()

    def load_minute_page(self, asset: str, code: str, period: str, *,
                         before: str | None = None, limit: int = 501,
                         inclusive: bool = False):
        if self._market_bars is None:
            raise RuntimeError("V1 market-bar repository is not configured")
        return self._market_bars.load_minute_page(
            asset, code, period, before=before, limit=limit, inclusive=inclusive,
        )

    def get_bond_profile(self, code: str) -> tuple[Any, ...] | None:
        return self._repository.get_bond_profile(code)

    def get_bond_name(self, code: str) -> str | None:
        return self._repository.get_bond_name(code)

    def get_paper_method_config(self, strategy_id: str, version: int) -> tuple[Any, ...] | None:
        return self._repository.get_paper_method_config(strategy_id, version)


__all__ = ["V1BacktestReadService"]
