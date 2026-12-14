"""Durable, separate storage for externally sourced broker order/fill evidence."""
from __future__ import annotations

from infrastructure.persistence.sqlite import SQLiteDatabaseTarget, execute_schema_transaction

from contextlib import closing
import json
import sqlite3
from typing import Any, Mapping, Sequence


class ExternalBrokerEvidenceError(ValueError):
    """External broker evidence conflicts with immutable provenance."""


class ExternalBrokerEvidenceRepository:
    def __init__(self, database_path: str):
        self._database_target = SQLiteDatabaseTarget(database_path)
        self.database_path = self._database_target.database
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        return self._database_target.connect(timeout=30, busy_timeout_ms=30000, foreign_keys=True)

    def _initialize(self) -> None:
        with closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            execute_schema_transaction(db, """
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
                CREATE TRIGGER IF NOT EXISTS external_broker_order_mappings_no_update
                    BEFORE UPDATE ON external_broker_order_mappings
                    BEGIN SELECT RAISE(ABORT,'external broker order mappings are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS external_broker_order_mappings_no_delete
                    BEFORE DELETE ON external_broker_order_mappings
                    BEGIN SELECT RAISE(ABORT,'external broker order mappings are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS external_broker_fills_no_update
                    BEFORE UPDATE ON external_broker_fills
                    BEGIN SELECT RAISE(ABORT,'external broker fill evidence is immutable'); END;
                CREATE TRIGGER IF NOT EXISTS external_broker_fills_no_delete
                    BEFORE DELETE ON external_broker_fills
                    BEGIN SELECT RAISE(ABORT,'external broker fill evidence is immutable'); END;
            """)
\n    def create_order_mapping(self, mapping: Mapping[str, Any]) -> dict[str, Any]:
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
                payload = json.dumps(
                    dict(candidate), ensure_ascii=False, sort_keys=True,
                    separators=(",", ":"), allow_nan=False,
                )
                key = (source, external_account_id, str(candidate["trade_date"]), str(candidate["external_deal_id"]))
                existing = db.execute(
                    """SELECT payload_json FROM external_broker_fills
                       WHERE source=? AND external_account_id=? AND trade_date=? AND external_deal_id=?""",
                    key,
                ).fetchone()
                if existing is not None:
                    previous = json.loads(existing["payload_json"])
                    raw_fields = (
                        "external_deal_id", "trade_date", "external_order_id", "symbol",
                        "side", "timestamp", "quantity", "price", "fee", "gross_amount", "fill_id",
                    )
                    previous_raw = {field: previous.get(field) for field in raw_fields}
                    current_raw = {field: candidate.get(field) for field in raw_fields}
                    if previous_raw != current_raw:
                        db.rollback()
                        raise ExternalBrokerEvidenceError(
                            f"broker deal identity already exists with different source fields: {key[2]} / {key[3]}"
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
        clauses = ["f.source=?", "f.external_account_id=?"]
        params: list[Any] = [source, external_account_id]
        if run_id is not None:
            clauses.append("COALESCE(m.run_id,f.run_id)=?")
            params.append(run_id)
        with closing(self._connect()) as db:
            rows = db.execute(
                """SELECT f.*,
                   m.v2_account_id AS mapped_v2_account_id,
                   m.v2_order_id AS mapped_v2_order_id,
                   m.run_id AS mapped_run_id,
                   m.snapshot_id AS mapped_snapshot_id,
                   m.timeframe AS mapped_timeframe,
                   m.strategy_version AS mapped_strategy_version
                   FROM external_broker_fills f
                   LEFT JOIN external_broker_order_mappings m
                     ON m.source=f.source
                    AND m.external_account_id=f.external_account_id
                    AND m.external_order_id=f.external_order_id
                   WHERE """ + " AND ".join(clauses)
                + " ORDER BY f.timestamp,f.fill_id", params,
            ).fetchall()
        return self._decode_fill_rows(rows)

    def list_fills(self, *, run_id: str, source: str | None = None) -> list[dict[str, Any]]:
        clauses = ["COALESCE(m.run_id,f.run_id)=?"]
        params: list[Any] = [run_id]
        if source:
            clauses.append("f.source=?")
            params.append(source)
        with closing(self._connect()) as db:
            rows = db.execute(
                """SELECT f.*,
                   m.v2_account_id AS mapped_v2_account_id,
                   m.v2_order_id AS mapped_v2_order_id,
                   m.run_id AS mapped_run_id,
                   m.snapshot_id AS mapped_snapshot_id,
                   m.timeframe AS mapped_timeframe,
                   m.strategy_version AS mapped_strategy_version
                   FROM external_broker_fills f
                   LEFT JOIN external_broker_order_mappings m
                     ON m.source=f.source
                    AND m.external_account_id=f.external_account_id
                    AND m.external_order_id=f.external_order_id
                   WHERE """ + " AND ".join(clauses)
                + " ORDER BY f.timestamp,f.fill_id", params,
            ).fetchall()
        return self._decode_fill_rows(rows)

    @staticmethod
    def _decode_fill_rows(rows: Sequence[sqlite3.Row]) -> list[dict[str, Any]]:
        result = []
        mapping_fields = {
            "v2_account_id": "mapped_v2_account_id",
            "v2_order_id": "mapped_v2_order_id",
            "run_id": "mapped_run_id",
            "snapshot_id": "mapped_snapshot_id",
            "timeframe": "mapped_timeframe",
            "strategy_version": "mapped_strategy_version",
        }
        for row in rows:
            item = dict(row)
            payload = json.loads(item.pop("payload_json"))
            blockers = list(json.loads(item.pop("blockers_json")))
            for target, source in mapping_fields.items():
                mapped_value = item.pop(source, None)
                if mapped_value:
                    item[target] = mapped_value
                    payload[target] = mapped_value
            if item.get("v2_order_id") and item.get("run_id"):
                blockers = [value for value in blockers if value != "UNMAPPED_V2_ORDER"]
            if not item.get("external_order_id") and "MISSING_BROKER_ORDER_NO" not in blockers:
                blockers.append("MISSING_BROKER_ORDER_NO")
            if item.get("fee") is None and "MISSING_VERIFIED_FEE" not in blockers:
                blockers.append("MISSING_VERIFIED_FEE")
            item["blockers"] = blockers
            item["accounting_eligible"] = not blockers
            payload.update({
                "v2_account_id": item.get("v2_account_id"),
                "v2_order_id": item.get("v2_order_id"),
                "run_id": item.get("run_id"),
                "snapshot_id": item.get("snapshot_id"),
                "timeframe": payload.get("timeframe") or item.get("timeframe"),
                "strategy_version": payload.get("strategy_version") or item.get("strategy_version"),
                "blockers": blockers,
                "accounting_eligible": not blockers,
            })
            item["payload"] = payload
            result.append(item)
        return result
