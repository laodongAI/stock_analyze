"""Infrastructure adapter for the historical V1 strategy-set ledger."""
from __future__ import annotations

from typing import Any


class LegacyStrategySetReadRepository:
    def __init__(self, store_module: Any) -> None:
        self._store = store_module

    def list_recent_backtest_ids(self, limit: int = 30) -> list[str]:
        from stock_analysis import store
        with store.connect() as connection:
            rows = connection.execute(
                "SELECT run_id FROM rs_backtest ORDER BY created_at DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [str(row[0]) for row in rows]

    def latest_backtest(self, strategy_id: str, version: int | None = None):
        return self._store.latest_backtest(strategy_id, version)

    def latest_review(self, strategy_id: str, version: int | None = None):
        return self._store.latest_review(strategy_id, version)

    def list_events(self, source: str, strategy_id: str, version: int,
                    *, day: str, event_type: str, limit: int):
        return self._store.list_events(
            source, strategy_id, version, day=day, event_type=event_type, limit=limit,
        )

    def get_backtest(self, run_id: str):
        return self._store.get_backtest(run_id)

    def paper_enabled_versions(self):
        return self._store.paper_enabled_versions()

    def list_positions(self, strategy_id: str, version: int, status: str | None = None):
        return self._store.list_positions(strategy_id, version, status=status)

    def list_orders(self, strategy_id: str, version: int, status: str | None = None):
        return self._store.list_orders(strategy_id, version, status=status)

    def trading_days_with_trades(self, source: str, strategy_id: str, version: int):
        return self._store.trading_days_with_trades(source, strategy_id, version)

    def ensure_schema(self) -> None:
        self._store.ensure_schema()

    def list_trades(self, *, source: str, strategy_id: str | None,
                    version: int | None, day: str | None, limit: int,
                    code: str | None = None):
        return self._store.list_trades(
            source=source, strategy_id=strategy_id, version=version,
            day=day, code=code, limit=limit,
        )

    def trade_metrics(self, source: str, strategy_id: str, version: int, *, day: str | None = None):
        return self._store.trade_metrics(source, strategy_id, version, day=day)

    def list_versions(self, strategy_id: str | None = None):
        return self._store.list_versions(strategy_id)

    def list_run_configs(self):
        return self._store.list_run_configs()

    def get_review(self, day: str, strategy_id: str, version: int):
        return self._store.get_review(day, strategy_id, version)

    def latest_review(self, strategy_id: str, version: int | None = None):
        return self._store.latest_review(strategy_id, version)

    def list_reviews(self):
        return self._store.list_reviews()

    def list_iterations(self, strategy_id: str | None = None, limit: int = 200):
        return self._store.list_iterations(strategy_id, limit=limit)

    def get_iteration(self, iteration_id: str):
        return self._store.get_iteration(iteration_id)



class LegacyStrategySetCalendar:
    """Calendar adapter retaining V1 exchange-time and holiday semantics."""
    def __init__(self, store_module: Any) -> None:
        self._store = store_module

    def exchange_local_datetime(self, value=None):
        return self._store._exchange_local_datetime(value)

    def is_trading_time(self, value=None) -> bool:
        return bool(self._store.is_trading_time(value))

    def is_trading_day(self, value) -> bool:
        return bool(self._store.is_trading_day(value))


def legacy_strategy_set_evolution_status() -> dict[str, Any]:
    from stock_analysis import strategy_set_evolution
    return strategy_set_evolution.status()


__all__ = ["LegacyStrategySetReadRepository", "LegacyStrategySetCalendar", "legacy_strategy_set_evolution_status"]
