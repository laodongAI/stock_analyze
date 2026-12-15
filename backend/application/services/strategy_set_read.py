"""Application read use cases for the legacy strategy-set paper ledger."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

_NODES = [9 * 60 + 30 + 15 * k for k in range(1, 9)] + [13 * 60 + 15 * k for k in range(1, 9)]


class StrategySetReadService:
    def __init__(self, repository: Any, evolution_status: Any, *,
                 calendar: Any = None, presets: Any = ()) -> None:
        self._repository = repository
        self._evolution_status = evolution_status
        self._calendar = calendar
        self._presets = tuple(presets)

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

    @staticmethod
    def _sum_metrics(items: list[dict[str, Any]]) -> dict[str, Any]:
        trades = sum(int(item.get("trades") or 0) for item in items)
        wins = sum(int(item.get("wins") or 0) for item in items)
        return {
            "trades": trades, "wins": wins,
            "pnl": round(sum(float(item.get("pnl") or 0) for item in items), 2),
            "fees": round(sum(float(item.get("fees") or 0) for item in items), 2),
            "win_rate": round(wins / trades, 4) if trades else 0.0,
        }

    @staticmethod
    def _hhmm(minute: int) -> str:
        return f"{minute // 60:02d}:{minute % 60:02d}"

    def node_clock(self, now: datetime | None = None) -> dict[str, Any]:
        if self._calendar is None:
            raise RuntimeError("strategy-set calendar is not configured")
        current = self._calendar.exchange_local_datetime(now)
        minute = current.hour * 60 + current.minute
        trading = self._calendar.is_trading_time(current)
        out: dict[str, Any] = {
            "now": current.strftime("%Y-%m-%d %H:%M:%S"), "market_open": trading,
        }
        if trading:
            distance, node = min((abs(minute - value), value) for value in _NODES)
            phase = "AT" if minute == node else "POST" if minute > node else "PRE"
            out.update({
                "phase": phase if distance <= 5 else "off",
                "node": self._hhmm(node), "minutes_to_node": node - minute,
                "in_window": distance <= 5,
            })
        else:
            out.update({"phase": "closed", "node": None, "in_window": False})
        upcoming: list[datetime] = []
        if self._calendar.is_trading_day(current.date()):
            upcoming = [
                current.replace(hour=value // 60, minute=value % 60, second=0, microsecond=0)
                for value in _NODES
            ]
            upcoming = [value for value in upcoming if value > current]
        if not upcoming:
            day = current.date() + timedelta(days=1)
            while not self._calendar.is_trading_day(day):
                day += timedelta(days=1)
            first = _NODES[0]
            upcoming = [current.replace(
                year=day.year, month=day.month, day=day.day,
                hour=first // 60, minute=first % 60, second=0, microsecond=0,
            )]
        target = upcoming[0]
        out.update({
            "next_node": target.strftime("%H:%M"), "next_node_at": target.isoformat(),
            "seconds_to_next_node": max(0, int((target - current).total_seconds())),
        })
        return out

    def overview(self, engine_status: dict[str, Any], market_gate: dict[str, Any],
                 now: datetime | None = None) -> dict[str, Any]:
        self._repository.ensure_schema()
        current = self._calendar.exchange_local_datetime(now)
        today = current.date().isoformat()
        versions = self._repository.list_versions()
        configs = self._repository.list_run_configs()
        by_id: dict[str, list[dict[str, Any]]] = {}
        for record in versions:
            by_id.setdefault(record["strategy_id"], []).append(record)
        live = {
            (item["strategy_id"], item["version"]): item
            for item in engine_status.get("sessions", [])
        }
        known = [item.strategy_id for item in self._presets]
        order = known + sorted(set(by_id) - set(known))
        sets = []
        for strategy_id in order:
            rows = sorted(by_id.get(strategy_id, []), key=lambda item: item["version"])
            runs = [item for item in configs if item["strategy_id"] == strategy_id]
            active = next(
                (item["version"] for item in runs if item["is_active"]),
                rows[-1]["version"] if rows else None,
            )
            paper_versions = [item["version"] for item in runs if item["paper_enabled"]]
            latest = rows[-1] if rows else None
            paper_today = self._sum_metrics([
                self._repository.trade_metrics("paper", strategy_id, version, day=today)
                for version in paper_versions
            ])
            paper_total = self._sum_metrics([
                self._repository.trade_metrics("paper", strategy_id, version)
                for version in paper_versions
            ])
            backtest = self._repository.latest_backtest(strategy_id, active) if active else None
            sets.append({
                "strategy_id": strategy_id,
                "name": latest["name"] if latest else strategy_id,
                "description": latest["description"] if latest else "",
                "regularities": latest["definition"].get("regularities", "") if latest else "",
                "latest_version": latest["version"] if latest else None,
                "active_version": active, "paper_versions": paper_versions,
                "versions": [{
                    "version": item["version"], "origin": item["origin"],
                    "created_at": item["created_at"], "parent_version": item["parent_version"],
                    "reason": item["reason"],
                    "is_active": any(
                        config["version"] == item["version"] and config["is_active"]
                        for config in runs
                    ),
                    "paper_enabled": item["version"] in paper_versions,
                } for item in rows],
                "paper": {
                    "today": paper_today, "total": paper_total,
                    "days": max((
                        len(self._repository.trading_days_with_trades("paper", strategy_id, version))
                        for version in paper_versions
                    ), default=0),
                },
                "backtest": None if not backtest else {
                    "metrics": backtest.get("metrics"), "window": backtest.get("window"),
                    "fills": backtest.get("fills"), "fees": backtest.get("fees"),
                    "events": backtest.get("events"),
                },
                "live": live.get((strategy_id, active)),
            })
        return {
            "ok": True, "paper_only": True, "as_of": current.isoformat(),
            "node_clock": self.node_clock(current), "market_gate": market_gate,
            "engine": engine_status, "sets": sets,
        }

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

    def board(self, engine_rows: list[dict[str, Any]]) -> dict[str, Any]:
        current = self._calendar.exchange_local_datetime()
        return {"ok": True, "paper_only": True, "boards": engine_rows,
                "updated_at": current.isoformat()}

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
