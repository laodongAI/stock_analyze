"""Durable, separate storage for externally sourced broker order/fill evidence."""
from __future__ import annotations

from contextlib import closing
import json
import sqlite3
from typing import Any, Mapping, Sequence


class ExternalBrokerEvidenceError(ValueError):
    """External broker evidence conflicts with immutable provenance."""


class ExternalBrokerEvidenceRepository:
    def __init__(self, database_path: str):
        self.database_path = database_path
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database_path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=30000")
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def _initialize(self) -> None:
        with closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS external_broker_order_mappings (
                    source TEXT NOT NULL,
                    external_account_id TEXT NOT NULL,
                    external_order_id TEXT NOT NULL,
                    v2_account_id TEXT NOT NULL,
                    v2_order_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    snapshot_id TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    strategy_version TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(source, external_account_id, external_order_id)
                );
                CREATE INDEX IF NOT EXISTS idx_external_order_map_run
                    ON external_broker_order_mappings(run_id, external_account_id);
                CREATE TABLE IF NOT EXISTS external_broker_fills (
                    source TEXT NOT NULL,
                    external_account_id TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    external_deal_id TEXT NOT NULL,
                    external_order_id TEXT,
                    v2_account_id TEXT,
                    v2_order_id TEXT,
                    run_id TEXT,
                    snapshot_id TEXT,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL CHECK(side IN ('BUY','SELL')),
                    timestamp TEXT NOT NULL,
                    quantity INTEGER NOT NULL CHECK(quantity > 0),
                    price REAL NOT NULL CHECK(price > 0),
                    fee REAL,
                    gross_amount REAL,
                    fill_id TEXT NOT NULL,
                    accounting_eligible INTEGER NOT NULL CHECK(accounting_eligible IN (0,1)),
                    blockers_json TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(source, external_account_id, trade_date, external_deal_id)
                );
                CREATE INDEX IF NOT EXISTS idx_external_fills_run
                    ON external_broker_fills(run_id, external_account_id, timestamp, fill_id);
            """)
            db.commit()

    def create_order_mapping(self, mapping: Mapping[str, Any]) -> dict[str, Any]:
        required = (
            "source", "external_account_id", "external_order_id", "v2_account_id",
            "v2_order_id", "run_id", "snapshot_id", "timeframe", "strategy_version",
        )
        if any(not isinstance(mapping.get(key), str) or not mapping[key].strip() for key in required):
            raise ExternalBrokerEvidenceError("external order mapping is missing required provenance")
        values = tuple(mapping[key].strip() for key in required)
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                """SELECT * FROM external_broker_order_mappings
                   WHERE source=? AND external_account_id=? AND external_order_id=?""",
                values[:3],
            ).fetchone()
            if existing is not None:
                current = {key: existing[key] for key in required}
                requested = dict(zip(required, values))
                if current != requested:
                    db.rollback()
                    raise ExternalBrokerEvidenceError(
                        "external order mapping is immutable; conflicting mapping already exists"
                    )
                db.commit()
                return dict(existing)
            db.execute(
                """INSERT INTO external_broker_order_mappings
                   (source,external_account_id,external_order_id,v2_account_id,v2_order_id,
                    run_id,snapshot_id,timeframe,strategy_version)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                values,
            )
            db.commit()
            row = db.execute(
                """SELECT * FROM external_broker_order_mappings
                   WHERE source=? AND external_account_id=? AND external_order_id=?""",
                values[:3],
            ).fetchone()
            return dict(row)

    def list_order_mappings(
        self, *, source: str, external_account_id: str, run_id: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["source=?", "external_account_id=?"]
        params: list[Any] = [source, external_account_id]
        if run_id:
            clauses.append("run_id=?")
            params.append(run_id)
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM external_broker_order_mappings WHERE "
                + " AND ".join(clauses) + " ORDER BY external_order_id", params,
            ).fetchall()
        return [dict(row) for row in rows]

    def persist_candidates(
        self, *, source: str, external_account_id: str,
        candidates: Sequence[Mapping[str, Any]],
    ) -> dict[str, Any]:
        inserted = 0
        replayed = 0
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            for candidate in candidates:
                required = (
                    "external_deal_id", "trade_date", "symbol", "side", "timestamp",
                    "quantity", "price", "fill_id",
                )
                if any(candidate.get(key) is None for key in required):
                    db.rollback()
                    raise ExternalBrokerEvidenceError("normalized candidate is missing mapped provenance")
                payload = json.dumps(dict(candidate), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
                key = (source, external_account_id, str(candidate["trade_date"]), str(candidate["external_deal_id"]))
                existing = db.execute(
                    """SELECT payload_json FROM external_broker_fills
                       WHERE source=? AND external_account_id=? AND trade_date=? AND external_deal_id=?""",
                    key,
                ).fetchone()
                if existing is not None:
                    if existing["payload_json"] != payload:
                        db.rollback()
                        raise ExternalBrokerEvidenceError(
                            f"broker deal identity already exists with different payload: {key[2]} / {key[3]}"
                        )
                    replayed += 1
                    continue
                db.execute(
                    """INSERT INTO external_broker_fills
                       (source,external_account_id,trade_date,external_deal_id,external_order_id,
                        v2_account_id,v2_order_id,run_id,snapshot_id,symbol,side,timestamp,
                        quantity,price,fee,gross_amount,fill_id,accounting_eligible,
                        blockers_json,payload_json)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        source, external_account_id, key[2], key[3],
                        candidate.get("external_order_id"), candidate.get("v2_account_id"),
                        candidate.get("v2_order_id"), candidate.get("run_id"), candidate.get("snapshot_id"),
                        candidate["symbol"], candidate["side"], candidate["timestamp"],
                        candidate["quantity"], candidate["price"], candidate.get("fee"),
                        candidate.get("gross_amount"), candidate["fill_id"],
                        1 if candidate.get("accounting_eligible") is True else 0,
                        json.dumps(candidate.get("blockers") or [], ensure_ascii=False),
                        payload,
                    ),
                )
                inserted += 1
            db.commit()
        return {"inserted": inserted, "replayed": replayed}

    def list_account_fills(
        self, *, source: str, external_account_id: str, run_id: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["source=?", "external_account_id=?"]
        params: list[Any] = [source, external_account_id]
        if run_id is not None:
            clauses.append("run_id=?")
            params.append(run_id)
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM external_broker_fills WHERE " + " AND ".join(clauses)
                + " ORDER BY timestamp,fill_id", params,
            ).fetchall()
        return self._decode_fill_rows(rows)

    def list_fills(self, *, run_id: str, source: str | None = None) -> list[dict[str, Any]]:
        clauses = ["run_id=?"]
        params: list[Any] = [run_id]
        if source:
            clauses.append("source=?")
            params.append(source)
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM external_broker_fills WHERE " + " AND ".join(clauses)
                + " ORDER BY timestamp,fill_id", params,
            ).fetchall()
        return self._decode_fill_rows(rows)

    @staticmethod
    def _decode_fill_rows(rows: Sequence[sqlite3.Row]) -> list[dict[str, Any]]:
        result = []
        for row in rows:
            item = dict(row)
            item["accounting_eligible"] = bool(item["accounting_eligible"])
            item["blockers"] = json.loads(item.pop("blockers_json"))
            item["payload"] = json.loads(item.pop("payload_json"))
            result.append(item)
        return result
