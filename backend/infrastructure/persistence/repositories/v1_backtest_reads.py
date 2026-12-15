"""Infrastructure reads for V1 legacy backtest and fusion-paper evidence."""
from __future__ import annotations

import sqlite3
from typing import Any, Callable


class SQLiteV1BacktestReadRepository:
    def __init__(self, connection_factory: Callable[[], sqlite3.Connection]) -> None:
        self._connection_factory = connection_factory

    def paper_exit_summary(self, strategy_id: str) -> tuple[int, float]:
        with self._connection_factory() as connection:
            row = connection.execute(
                "SELECT COUNT(*),COALESCE(SUM(pnl),0) FROM fusion_paper_event "
                "WHERE strategy_id=? AND event_type='exit' AND pnl IS NOT NULL",
                (strategy_id,),
            ).fetchone()
        return (int(row[0] or 0), float(row[1] or 0))

    def list_paper_fills(
        self, strategy_id: str, version: int, code: str,
        start_utc: str, end_utc: str,
    ) -> list[tuple[Any, ...]]:
        with self._connection_factory() as connection:
            return connection.execute(
                """SELECT o.side,o.signal_at,f.bar_at,f.price,f.quantity,f.fee,f.slippage
                   FROM fusion_paper_fill f JOIN fusion_paper_order o ON o.order_id=f.order_id
                   WHERE o.strategy_id=? AND o.strategy_version=? AND o.code=?
                     AND f.bar_at>=? AND f.bar_at<=?
                   ORDER BY f.bar_at""",
                (strategy_id, version, code, start_utc, end_utc),
            ).fetchall()

    def paper_exit_summary_for_code(
        self, strategy_id: str, version: int, code: str,
        start_utc: str, end_utc: str,
    ) -> tuple[float, int]:
        with self._connection_factory() as connection:
            row = connection.execute(
                """SELECT COALESCE(SUM(pnl),0),COUNT(*) FROM fusion_paper_event
                   WHERE strategy_id=? AND strategy_version=? AND code=? AND event_type='exit'
                     AND occurred_at>=? AND occurred_at<=?""",
                (strategy_id, version, code, start_utc, end_utc),
            ).fetchone()
        return (float(row[0] or 0), int(row[1] or 0))

    def list_paper_signals(
        self, strategy_id: str, version: int, code: str,
        start_utc: str, end_utc: str,
    ) -> list[tuple[Any, ...]]:
        with self._connection_factory() as connection:
            return connection.execute(
                """SELECT event_type,occurred_at,payload_json FROM fusion_paper_event
                   WHERE strategy_id=? AND strategy_version=? AND code=?
                     AND event_type IN ('signal','risk_reject')
                     AND occurred_at>=? AND occurred_at<=? ORDER BY occurred_at""",
                (strategy_id, version, code, start_utc, end_utc),
            ).fetchall()

    def list_approved_strategy_ids(self) -> list[str]:
        with self._connection_factory() as connection:
            rows = connection.execute(
                "SELECT DISTINCT strategy_id FROM fusion_live_approval WHERE approved=1"
            ).fetchall()
        return [str(row[0]) for row in rows]

    def get_bond_profile(self, code: str) -> tuple[Any, ...] | None:
        with self._connection_factory() as connection:
            return connection.execute(
                "SELECT listing_date,status FROM bond_profile WHERE code=?", (code,),
            ).fetchone()

    def get_bond_name(self, code: str) -> str | None:
        with self._connection_factory() as connection:
            row = connection.execute(
                "SELECT name FROM bond_profile WHERE code=?", (code,),
            ).fetchone()
        return str(row[0]) if row and row[0] else None

    def get_paper_method_config(self, strategy_id: str, version: int) -> tuple[Any, ...] | None:
        with self._connection_factory() as connection:
            return connection.execute(
                """SELECT initial_cash,max_position_quantity,max_single_position_ratio,
                          max_total_exposure,max_daily_loss_ratio,max_trade_risk_ratio
                   FROM fusion_paper_method_config
                   WHERE strategy_id=? AND strategy_version=?""",
                (strategy_id, version),
            ).fetchone()


__all__ = ["SQLiteV1BacktestReadRepository"]
