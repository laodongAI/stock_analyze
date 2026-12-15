"""Infrastructure repository for the optional V1 bond-terms extension columns."""
from __future__ import annotations

import sqlite3
from typing import Any, Callable


class SQLiteV1BondTermsRepository:
    def __init__(self, connection_factory: Callable[[], sqlite3.Connection]) -> None:
        self._connection_factory = connection_factory

    def get_risk_fields(self, code: str) -> dict[str, Any]:
        wanted = (
            "expire_date", "redeem_trig_price", "updated_at",
            "rating", "pure_bond_value", "floor_premium",
        )
        with self._connection_factory() as connection:
            columns = {
                row[1] for row in connection.execute(
                    "PRAGMA table_info(bond_terms)"
                ).fetchall()
            }
            if not columns or not all(name in columns for name in wanted):
                return {}
            row = connection.execute(
                "SELECT " + ",".join(wanted) + " FROM bond_terms WHERE code=?",
                (code,),
            ).fetchone()
        return dict(zip(wanted, row, strict=True)) if row else {}


__all__ = ["SQLiteV1BondTermsRepository"]
