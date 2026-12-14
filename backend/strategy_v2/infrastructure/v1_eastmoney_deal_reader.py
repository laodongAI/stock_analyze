"""Read-only bridge from V1 EastMoney OCR deal table into V2 evidence candidates."""
from __future__ import annotations

import json
from contextlib import closing
from pathlib import Path
import sqlite3
from typing import Any


class V1EastMoneyDealReadError(ValueError):
    """The V1 OCR deal table cannot be safely read."""


class V1EastMoneyDealReader:
    REQUIRED_COLUMNS = {
        "trade_date", "ts", "code", "side", "price", "num",
        "amount", "deal_no", "order_no", "raw",
    }

    def __init__(self, database_path: str = "data_cache/store.db") -> None:
        self.database_path = str(Path(database_path).expanduser().resolve())

    def _connect(self) -> sqlite3.Connection:
        path = Path(self.database_path)
        if not path.is_file():
            raise FileNotFoundError(f"V1 OCR database not found: {path.name}")
        connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA busy_timeout=15000")
        return connection

    def load_deals(self, *, limit: int = 2000) -> dict[str, Any]:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("deal limit must be a positive integer")
        limit = min(limit, 10000)
        with closing(self._connect()) as db:
            table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='em_deal'"
            ).fetchone()
            if table is None:
                raise V1EastMoneyDealReadError("V1 OCR database has no em_deal table")
            columns = {
                row["name"] for row in db.execute("PRAGMA table_info(em_deal)").fetchall()
            }
            missing = sorted(self.REQUIRED_COLUMNS - columns)
            if missing:
                raise V1EastMoneyDealReadError(
                    "V1 em_deal schema is missing required columns: " + ", ".join(missing)
                )
            selected = [
                "trade_date", "ts", "code", "side", "price", "num",
                "amount", "deal_no", "order_no", "raw",
            ]
            if "id" in columns:
                query = "SELECT " + ",".join(selected) + " FROM em_deal ORDER BY id DESC LIMIT ?"
            else:
                query = "SELECT " + ",".join(selected) + " FROM em_deal ORDER BY trade_date DESC,ts DESC LIMIT ?"
            rows = db.execute(query, (limit,)).fetchall()

        normalized_rows = []
        missing_deal_id_count = 0
        for row in reversed(rows):
            raw = {}
            try:
                parsed = json.loads(row["raw"]) if row["raw"] else {}
                if isinstance(parsed, dict):
                    raw = parsed
            except (TypeError, ValueError):
                raw = {}
            deal_no = str(row["deal_no"] or "").strip()
            if not deal_no:
                missing_deal_id_count += 1
                continue
            fee = raw.get("fee")
            if fee is None:
                fee = raw.get("手续费")
            item = {
                "trade_date": str(row["trade_date"] or "").strip(),
                "ts": str(row["ts"] or "").strip(),
                "code": str(row["code"] or "").strip(),
                "side": str(row["side"] or "").strip(),
                "price": row["price"],
                "num": row["num"],
                "amount": row["amount"],
                "deal_no": deal_no,
                "order_no": str(row["order_no"] or "").strip(),
            }
            if isinstance(fee, (int, float)) and not isinstance(fee, bool):
                item["fee"] = fee
            normalized_rows.append(item)
        return {
            "source": "v1_em_deal_read_only",
            "database": Path(self.database_path).name,
            "rows": normalized_rows,
            "row_count": len(normalized_rows),
            "missing_deal_id_count": missing_deal_id_count,
            "requested_limit": limit,
        }
