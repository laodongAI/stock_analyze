"""Infrastructure adapter for the V1 strategy-set paper ledger."""
from __future__ import annotations

from typing import Any


class LegacyStrategySetLiveLedger:
    def __init__(self, repository: Any) -> None:
        self._repository = repository

    def record_events(self, records, source: str) -> None:
        self._repository.record_events(records, source)

    def record_fill(self, record, source: str) -> None:
        self._repository.record_fill(record, source)

    def record_trade(self, record, source: str) -> None:
        self._repository.record_trade(record, source)

    def upsert_order(self, record) -> None:
        self._repository.upsert_order(record)

    def upsert_position(self, record) -> None:
        self._repository.upsert_position(record)

    def save_account(self, strategy_id: str, version: int, source: str,
                     cash: float, initial_cash: float) -> None:
        self._repository.save_account(
            strategy_id, version, source, cash, initial_cash,
        )

    def paper_enabled_versions(self):
        return self._repository.paper_enabled_versions()

    def load_strategy_set(self, strategy_id: str, version: int):
        return self._repository.load_strategy_set(strategy_id, version)

    def list_positions(self, strategy_id: str, version: int, status: str | None = None):
        return self._repository.list_positions(strategy_id, version, status=status)

    def get_account(self, strategy_id: str, version: int, source: str):
        return self._repository.get_account(strategy_id, version, source)

    def list_orders(self, strategy_id: str, version: int, status: str | None = None):
        return self._repository.list_orders(strategy_id, version, status=status)

    def trade_metrics(self, source: str, strategy_id: str, version: int, *, day: str | None = None):
        return self._repository.trade_metrics(source, strategy_id, version, day=day)

    def list_fills(self, source: str, strategy_id: str, version: int, *,
                   code: str | None = None, limit: int = 2000):
        return self._repository.list_fills(
            source, strategy_id, version, code=code, limit=limit,
        )


__all__ = ["LegacyStrategySetLiveLedger"]
