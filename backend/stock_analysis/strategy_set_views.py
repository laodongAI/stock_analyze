# -*- coding: utf-8 -*-
"""策略集监控视图聚合：总览、决策看板、对比表、成交流水。纯读操作，供 API 层调用。"""
from __future__ import annotations

from datetime import datetime
from typing import Any



# 15分钟节点（连续竞价时段内的Bar结束时刻）
_NODES = [9 * 60 + 30 + 15 * k for k in range(1, 9)] + [13 * 60 + 15 * k for k in range(1, 9)]


def _hhmm(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def node_clock(now: datetime | None = None) -> dict[str, Any]:
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().node_clock(now)

def _sum_metrics(items: list[dict[str, Any]]) -> dict[str, Any]:
    trades = sum(int(x.get("trades") or 0) for x in items)
    wins = sum(int(x.get("wins") or 0) for x in items)
    return {"trades": trades, "wins": wins, "pnl": round(sum(float(x.get("pnl") or 0) for x in items), 2),
            "fees": round(sum(float(x.get("fees") or 0) for x in items), 2),
            "win_rate": round(wins / trades, 4) if trades else 0.0}


def overview(engine_status: dict[str, Any], market_gate: dict[str, Any],
             now: datetime | None = None) -> dict[str, Any]:
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().overview(engine_status, market_gate, now)

def board(engine_rows: list[dict[str, Any]]) -> dict[str, Any]:
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().board(engine_rows)

def positions(engine_status: dict[str, Any]) -> dict[str, Any]:
    """Compatibility facade; paper-position aggregation is owned by Application."""
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().positions(engine_status)

def trades(source: str, strategy_id: str | None, version: int | None, day: str | None,
           limit: int) -> dict[str, Any]:
    """Compatibility facade; query aggregation is owned by Application."""
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().trades(source, strategy_id, version, day, limit)

def compare() -> dict[str, Any]:
    """Compatibility facade; paper/backtest comparison is owned by Application."""
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().compare()

def versions(strategy_id: str | None = None) -> dict[str, Any]:
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().versions(strategy_id)
# ---------------- 复盘 / 迭代 / 复盘K线 ----------------
def review(strategy_id: str | None = None, version: int | None = None, day: str | None = None) -> dict[str, Any]:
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
    """Compatibility facade; day-trade projection is owned by Application."""
    from app.dependencies import get_strategy_set_read_service
    return get_strategy_set_read_service().day_trades(source, strategy_id, version, code, day)


def kline(code: str, day: str, strategy_id: str | None = None,
          version: int | None = None, source: str = "paper") -> dict[str, Any]:
    """Compatibility facade; K-line review calculation is owned by Application."""
    from app.dependencies import get_strategy_set_kline_review_service
    return get_strategy_set_kline_review_service().get_kline(
        code, day, strategy_id, version, source,
    )
