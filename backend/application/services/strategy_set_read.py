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

    def ensure_schema(self) -> None:
        self._repository.ensure_schema()

    def day_trades(self, source: str, strategy_id: str | None, version: int | None,
                   code: str, day: str) -> list[dict[str, Any]]:
        if source == "paper":
            rows = self._repository.list_trades(
                source="paper", strategy_id=strategy_id, version=version,
                day=day, code=code, limit=500,
            )
        else:
            item = self._repository.latest_backtest(strategy_id, version) \
                if strategy_id and version else None
            rows = [
                trade for trade in (item or {}).get("trades") or []
                if str(trade.get("code")) == code and trade.get("day") == day
            ]
        return [{
            "trade_id": trade.get("trade_id"),
            "strategy_id": trade.get("strategy_id"),
            "version": trade.get("version"),
            "entry_time": trade.get("entry_at"),
            "exit_time": trade.get("exit_at"),
            "entry_price": trade.get("entry_price"),
            "exit_price": trade.get("exit_price"),
            "ret": trade.get("ret"), "pnl": trade.get("pnl"),
            "exit_reason": trade.get("exit_reason"),
            "stages": trade.get("stages") or [],
        } for trade in rows]

    def kline_review_context(self, strategy_id: str, version: int | None,
                             code: str, day: str, source: str) -> dict[str, Any]:
        record = (
            self._repository.latest_review(strategy_id, version)
            if version else self._repository.latest_review(strategy_id)
        )
        marks = [
            mark for mark in (record or {}).get("marks") or []
            if str(mark.get("code")) == code and mark.get("day") == day
        ]
        in_pool = None
        if source == "paper" and version:
            for event in self._repository.list_events(
                "paper", strategy_id, version, day=day, event_type="pool", limit=5,
            ):
                in_pool = code in {
                    str(item) for item in (event.get("detail") or {}).get("codes") or []
                }
        return {"marks": marks, "in_pool": in_pool}

    def positions(self, engine_status: dict[str, Any]) -> dict[str, Any]:
        self._repository.ensure_schema()
        out = []
        live = {
            (item["strategy_id"], item["version"]): item
            for item in engine_status.get("sessions", [])
        }
        for config in self._repository.paper_enabled_versions():
            sid, version = config["strategy_id"], config["version"]
            rows = self._repository.list_positions(sid, version, status="open")
            pending = {
                order["code"]: order
                for order in self._repository.list_orders(sid, version, status="pending")
            }
            for row in rows:
                quantity = row.get("quantity") or 0
                out.append({
                    **row, "strategy_id": sid, "version": version,
                    "avg_price": round(row["amount"] / quantity, 4) if quantity else None,
                    "pending": pending.get(row["code"]),
                })
        return {
            "ok": True, "paper_only": True, "positions": out,
            "sessions": engine_status.get("sessions", []),
        }

    @staticmethod
    def board(engine_rows: list[dict[str, Any]], updated_at: str) -> dict[str, Any]:
        return {"ok": True, "paper_only": True, "boards": engine_rows,
                "updated_at": updated_at}

    def compare(self) -> dict[str, Any]:
        self._repository.ensure_schema()
        backtests: dict[tuple[str, int], dict[str, Any]] = {}
        for run_id in self._repository.list_recent_backtest_ids(limit=30):
            record = self._repository.get_backtest(run_id)
            if not record:
                continue
            for item in (record.get("results") or {}).get("sets", []):
                key = (item.get("strategy_id"), int(item.get("version") or 0))
                backtests.setdefault(key, {
                    "run_id": run_id, "created_at": record["created_at"],
                    "metrics": item.get("metrics"), "window": record.get("window_start"),
                    "trades": (item.get("metrics") or {}).get("trades"),
                    "fees": item.get("fees"), "fills": item.get("fills"),
                })
        configs = {
            (item["strategy_id"], item["version"]): item
            for item in self._repository.list_run_configs()
        }
        rows = []
        for record in self._repository.list_versions():
            key = (record["strategy_id"], record["version"])
            config = configs.get(key, {})
            paper = self._repository.trade_metrics("paper", *key)
            days = self._repository.trading_days_with_trades("paper", *key)
            backtest = backtests.get(key)
            rows.append({
                "strategy_id": key[0], "version": key[1], "name": record["name"],
                "origin": record["origin"], "created_at": record["created_at"],
                "is_active": bool(config.get("is_active")),
                "paper_enabled": bool(config.get("paper_enabled")),
                "change_summary": record.get("change_summary"),
                "backtest": backtest,
                "paper": {
                    **paper, "days": len(days),
                    "first_day": days[0] if days else None,
                    "last_day": days[-1] if days else None,
                },
            })
        rows.sort(key=lambda item: (item["strategy_id"], item["version"]))
        return {"ok": True, "rows": rows}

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
