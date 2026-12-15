"""Compatibility facade for Application-owned strategy-set monitoring and review queries."""
from __future__ import annotations

from datetime import datetime
from typing import Any


def node_clock(now: datetime | None = None) -> dict[str, Any]:
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().node_clock(now)


def overview(engine_status: dict[str, Any], market_gate: dict[str, Any],
             now: datetime | None = None) -> dict[str, Any]:
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().overview(engine_status, market_gate, now)


def board(engine_rows: list[dict[str, Any]]) -> dict[str, Any]:
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().board(engine_rows)


def positions(engine_status: dict[str, Any]) -> dict[str, Any]:
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().positions(engine_status)


def trades(source: str, strategy_id: str | None, version: int | None,
           day: str | None, limit: int) -> dict[str, Any]:
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().trades(source, strategy_id, version, day, limit)


def compare() -> dict[str, Any]:
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().compare()


def versions(strategy_id: str | None = None) -> dict[str, Any]:
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().versions(strategy_id)


def review(strategy_id: str | None = None, version: int | None = None,
           day: str | None = None) -> dict[str, Any]:
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().review(strategy_id, version, day)


def iterations(strategy_id: str | None = None) -> dict[str, Any]:
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().iterations(strategy_id)


def iteration(iteration_id: str) -> Any:
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().iteration(iteration_id)


def _day_trades(source: str, strategy_id: str | None, version: int | None,
                code: str, day: str) -> list[dict]:
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().day_trades(source, strategy_id, version, code, day)


def kline(code: str, day: str, strategy_id: str | None = None,
          version: int | None = None, source: str = "paper") -> dict[str, Any]:
    from app.dependencies import get_strategy_set_kline_review_service
    return get_strategy_set_kline_review_service().get_kline(
        code, day, strategy_id, version, source,
    )


__all__ = [
    "node_clock", "overview", "board", "positions", "trades", "compare",
    "versions", "review", "iterations", "iteration", "kline",
]
