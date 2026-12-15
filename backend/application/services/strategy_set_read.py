"""Application read use cases for the legacy strategy-set paper ledger."""
from __future__ import annotations

from typing import Any


class StrategySetReadService:
    def __init__(self, repository: Any, evolution_status: Any) -> None:
        self._repository = repository
        self._evolution_status = evolution_status

    def trades(self, source: str, strategy_id: str | None, version: int | None,
               day: str | None, limit: int) -> dict[str, Any]:
        rows = self._repository.list_trades(
            source=source, strategy_id=strategy_id, version=version,
            day=day, limit=limit,
        )
        metrics = (
            self._repository.trade_metrics(source, strategy_id, version)
            if strategy_id and version else None
        )
        return {"ok": True, "source": source, "trades": rows, "summary": metrics}

    def versions(self, strategy_id: str | None = None) -> dict[str, Any]:
        self._repository.ensure_schema()
        return {
            "ok": True,
            "versions": self._repository.list_versions(strategy_id),
            "run_configs": self._repository.list_run_configs(),
        }

    def review(self, strategy_id: str | None = None, version: int | None = None,
               day: str | None = None) -> dict[str, Any]:
        self._repository.ensure_schema()
        record = None
        if strategy_id:
            record = (
                self._repository.get_review(day, strategy_id, version)
                if version and day
                else self._repository.latest_review(strategy_id, version)
            )
        return {
            "ok": True, "paper_only": True, "review": record,
            "available": self._repository.list_reviews(),
        }

    def iterations(self, strategy_id: str | None = None) -> dict[str, Any]:
        self._repository.ensure_schema()
        return {
            "ok": True,
            "iterations": self._repository.list_iterations(strategy_id, limit=200),
            "status": self._evolution_status(),
        }

    def iteration(self, iteration_id: str) -> Any:
        self._repository.ensure_schema()
        return self._repository.get_iteration(str(iteration_id))


__all__ = ["StrategySetReadService"]
