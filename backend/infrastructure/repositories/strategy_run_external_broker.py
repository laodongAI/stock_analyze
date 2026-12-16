# -*- coding: utf-8 -*-
"""Immutable external broker evidence linked to V1 run-scoped paper orders.

The repository stores broker evidence only. It never mutates strategy_run_ledger_fill,
cash, positions, or simulated order state; reconciliation is a read-only application use case.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from contextlib import closing
from typing import Any, Callable, Mapping, Sequence

from infrastructure.persistence.sqlite import execute_schema_transaction


class StrategyRunExternalBrokerError(ValueError):
    """Invalid, conflicting, or ambiguous V1 broker evidence."""


class StrategyRunExternalBrokerRepository:
    def __init__(self, connection_factory: Callable[[], sqlite3.Connection]):
        if not callable(connection_factory):
            raise TypeError("connection_factory must be callable")
        self._connection_factory = connection_factory
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        db = self._connection_factory()
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def _initialize(self) -> None:
        with closing(self._connect()) as db:
            db.execute("PRAGMA busy_timeout=30000")
            execute_schema_transaction(db, """
                    CREATE TABLE IF NOT EXISTS strategy_run_external_order_mapping (
                        source TEXT NOT NULL,
                        external_account_id TEXT NOT NULL,
                        external_order_id TEXT NOT NULL,
                        run_id TEXT NOT NULL,
                        internal_order_id TEXT NOT NULL,
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY(source, external_account_id, external_order_id)
                    );
                    CREATE INDEX IF NOT EXISTS idx_run_external_order_internal
                      ON strategy_run_external_order_mapping(run_id, internal_order_id);
                    CREATE TABLE IF NOT EXISTS strategy_run_external_fill_evidence (
                        source TEXT NOT NULL,
                        external_account_id TEXT NOT NULL,
                        trade_date TEXT NOT NULL,
                        external_deal_id TEXT NOT NULL,
                        external_order_id TEXT,
                        symbol TEXT NOT NULL,
                        side TEXT NOT NULL CHECK(side IN ('BUY','SELL')),
                        occurred_at TEXT NOT NULL,
                        quantity INTEGER NOT NULL CHECK(quantity > 0),
                        price REAL NOT NULL CHECK(price > 0),
                        fee REAL,
                        gross_amount REAL,
                        raw_payload_json TEXT NOT NULL,
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY(source, external_account_id, trade_date, external_deal_id)
                    );
                    CREATE INDEX IF NOT EXISTS idx_run_external_fill_order
                      ON strategy_run_external_fill_evidence(
                        source, external_account_id, external_order_id, occurred_at
                      );
                    CREATE TRIGGER IF NOT EXISTS strategy_run_external_order_mapping_no_update
                      BEFORE UPDATE ON strategy_run_external_order_mapping
                      BEGIN SELECT RAISE(ABORT, 'external order mapping is immutable'); END;
                    CREATE TRIGGER IF NOT EXISTS strategy_run_external_order_mapping_no_delete
                      BEFORE DELETE ON strategy_run_external_order_mapping
                      BEGIN SELECT RAISE(ABORT, 'external order mapping is immutable'); END;
                    CREATE TRIGGER IF NOT EXISTS strategy_run_external_fill_no_update
                      BEFORE UPDATE ON strategy_run_external_fill_evidence
                      BEGIN SELECT RAISE(ABORT, 'external fill evidence is immutable'); END;
                    CREATE TRIGGER IF NOT EXISTS strategy_run_external_fill_no_delete
                      BEFORE DELETE ON strategy_run_external_fill_evidence
                      BEGIN SELECT RAISE(ABORT, 'external fill evidence is immutable'); END;
                """)
            db.execute("BEGIN IMMEDIATE")
            columns = {row[1] for row in db.execute(
                "PRAGMA table_info(strategy_run_external_order_mapping)"
            ).fetchall()}
            if "run_context_json" not in columns:
                db.execute(
                    "ALTER TABLE strategy_run_external_order_mapping "
                    "ADD COLUMN run_context_json TEXT NOT NULL DEFAULT '{}'"
                )
            if "context_digest" not in columns:
                db.execute(
                    "ALTER TABLE strategy_run_external_order_mapping "
                    "ADD COLUMN context_digest TEXT NOT NULL DEFAULT ''"
                )
            db.commit()
            execute_schema_transaction(db, """
                CREATE TABLE IF NOT EXISTS strategy_run_external_reconciliation (
                    source TEXT NOT NULL,
                    external_account_id TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    external_deal_id TEXT NOT NULL,
                    batch_id TEXT NOT NULL,
                    run_id TEXT,
                    internal_order_id TEXT,
                    internal_fill_id TEXT,
                    status TEXT NOT NULL CHECK(status IN ('matched','unmatched','ambiguous','variance')),
                    blockers_json TEXT NOT NULL DEFAULT '[]',
                    comparison_json TEXT NOT NULL,
                    context_digest TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(source,external_account_id,trade_date,external_deal_id,batch_id)
                );
                CREATE INDEX IF NOT EXISTS idx_run_external_reconciliation_run
                  ON strategy_run_external_reconciliation(run_id,batch_id,status);
                CREATE UNIQUE INDEX IF NOT EXISTS uq_run_external_reconciliation_fill
                  ON strategy_run_external_reconciliation(run_id,internal_fill_id)
                  WHERE status='matched' AND internal_fill_id IS NOT NULL;
                CREATE UNIQUE INDEX IF NOT EXISTS uq_run_external_reconciliation_deal
                  ON strategy_run_external_reconciliation(source,external_account_id,trade_date,external_deal_id)
                  WHERE status='matched';
                CREATE TRIGGER IF NOT EXISTS strategy_run_external_reconciliation_no_update
                  BEFORE UPDATE ON strategy_run_external_reconciliation
                  BEGIN SELECT RAISE(ABORT, 'external reconciliation is immutable'); END;
                CREATE TRIGGER IF NOT EXISTS strategy_run_external_reconciliation_no_delete
                  BEFORE DELETE ON strategy_run_external_reconciliation
                  BEGIN SELECT RAISE(ABORT, 'external reconciliation is immutable'); END;
            """)

    @staticmethod
    def _required_text(row: Mapping[str, Any], key: str) -> str:
        value = row.get(key)
        if not isinstance(value, str) or not value.strip():
            raise StrategyRunExternalBrokerError(f"{key} is required")
        return value.strip()

    def create_order_mapping(self, mapping: Mapping[str, Any]) -> dict[str, Any]:
        source = self._required_text(mapping, "source")
        account = self._required_text(mapping, "external_account_id")
        external_order = self._required_text(mapping, "external_order_id")
        run_id = self._required_text(mapping, "run_id")
        internal_order = self._required_text(mapping, "internal_order_id")
        context = mapping.get("run_context")
        if context is not None:
            if not isinstance(context, Mapping):
                raise StrategyRunExternalBrokerError("run_context must be a mapping")
            context_digest = self._required_text(context, "context_digest")
            context_payload = dict(context)
            digest_payload = dict(context_payload)
            digest_payload.pop("context_digest", None)
            digest_payload.pop("internal_order", None)
            order_context_digest = self._required_text(context, "order_context_digest")
            digest_payload.pop("order_context_digest", None)
            canonical = json.dumps(
                digest_payload, ensure_ascii=False, sort_keys=True,
                separators=(",", ":"), allow_nan=False,
            )
            actual_digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            order_context = context_payload.get("internal_order")
            order_canonical = json.dumps(
                {"context_digest": context_digest, "internal_order": order_context},
                ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
            )
            actual_order_digest = hashlib.sha256(order_canonical.encode("utf-8")).hexdigest()
            if context_digest != actual_digest or order_context_digest != actual_order_digest:
                raise StrategyRunExternalBrokerError("run/order context digest does not match canonical content")
            context_json = json.dumps(
                context_payload, ensure_ascii=False, sort_keys=True,
                separators=(",", ":"), allow_nan=False,
            )
        else:
            context_digest, context_json = "", "{}"
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            order = db.execute(
                """SELECT code,side,status,quantity,filled,signal_at
                   FROM strategy_run_ledger_order WHERE run_id=? AND order_id=?""",
                (run_id, internal_order),
            ).fetchone()
            if order is None:
                db.rollback()
                raise StrategyRunExternalBrokerError("mapped V1 run/order does not exist")
            if context is not None:
                run_context_run = context.get("run")
                run_context_order = context.get("internal_order")
                if not isinstance(run_context_run, Mapping) or not isinstance(run_context_order, Mapping):
                    db.rollback()
                    raise StrategyRunExternalBrokerError("run_context is missing run/order identity")
                try:
                    context_quantity = int(run_context_order.get("quantity") or 0)
                    context_filled = int(run_context_order.get("filled_quantity") or 0)
                except (TypeError, ValueError, OverflowError) as exc:
                    db.rollback()
                    raise StrategyRunExternalBrokerError("run_context order quantity/fill is invalid") from exc
                if (str(run_context_run.get("run_id") or "") != run_id
                        or str(run_context_order.get("order_id") or "") != internal_order
                        or str(run_context_order.get("code") or "") != str(order["code"])
                        or str(run_context_order.get("side") or "").upper() != str(order["side"]).upper()
                        or context_quantity != int(order["quantity"])
                        or context_filled != int(order["filled"])
                        or str(run_context_order.get("status") or "") != str(order["status"])
                        or str(run_context_order.get("signal_at") or "") != str(order["signal_at"])):
                    db.rollback()
                    raise StrategyRunExternalBrokerError(
                        "run context no longer matches the persisted internal order"
                    )
            key = (source, account, external_order)
            existing = db.execute(
                """SELECT source,external_account_id,external_order_id,run_id,internal_order_id,
                          run_context_json,context_digest
                   FROM strategy_run_external_order_mapping
                   WHERE source=? AND external_account_id=? AND external_order_id=?""", key,
            ).fetchone()
            requested = {
                "source": source, "external_account_id": account,
                "external_order_id": external_order, "run_id": run_id,
                "internal_order_id": internal_order,
                "run_context_json": context_json,
                "context_digest": context_digest,
            }
            if existing is not None:
                current = dict(existing)
                if current != requested:
                    db.rollback()
                    raise StrategyRunExternalBrokerError("external order mapping conflicts with immutable mapping")
                db.commit()
                return current
            db.execute(
                """INSERT INTO strategy_run_external_order_mapping
                   (source,external_account_id,external_order_id,run_id,internal_order_id,
                    run_context_json,context_digest)
                   VALUES(?,?,?,?,?,?,?)""",
                (source, account, external_order, run_id, internal_order,
                 context_json, context_digest),
            )
            db.commit()
        return requested

    def persist_fills(
        self, *, source: str, external_account_id: str,
        candidates: Sequence[Mapping[str, Any]],
    ) -> dict[str, int]:
        source = str(source or "").strip()
        account = str(external_account_id or "").strip()
        if not source or not account:
            raise StrategyRunExternalBrokerError("source and external_account_id are required")
        inserted = replayed = 0
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                for item in candidates:
                    deal = self._required_text(item, "external_deal_id")
                    trade_date = self._required_text(item, "trade_date")
                    symbol = self._required_text(item, "symbol")
                    side = self._required_text(item, "side").upper()
                    occurred_at = self._required_text(item, "occurred_at")
                    external_order = str(item.get("external_order_id") or "").strip() or None
                    quantity = int(item.get("quantity") or 0)
                    price = float(item.get("price") or 0)
                    fee = None if item.get("fee") is None else float(item["fee"])
                    gross = None if item.get("gross_amount") is None else float(item["gross_amount"])
                    if side not in {"BUY", "SELL"} or quantity <= 0:
                        raise StrategyRunExternalBrokerError("broker fill side/quantity is invalid")
                    if not math.isfinite(price) or price <= 0:
                        raise StrategyRunExternalBrokerError("broker fill price is invalid")
                    if fee is not None and (not math.isfinite(fee) or fee < 0):
                        raise StrategyRunExternalBrokerError("broker fill fee is invalid")
                    if gross is not None and (not math.isfinite(gross) or gross < 0):
                        raise StrategyRunExternalBrokerError("broker fill gross amount is invalid")
                    raw = json.dumps(dict(item), ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False, default=str)
                    key = (source, account, trade_date, deal)
                    existing = db.execute(
                        """SELECT raw_payload_json FROM strategy_run_external_fill_evidence
                           WHERE source=? AND external_account_id=? AND trade_date=? AND external_deal_id=?""",
                        key,
                    ).fetchone()
                    if existing is not None:
                        if str(existing[0]) != raw:
                            raise StrategyRunExternalBrokerError(
                                "external deal identity already exists with different raw payload"
                            )
                        replayed += 1
                        continue
                    db.execute(
                        """INSERT INTO strategy_run_external_fill_evidence
                           (source,external_account_id,trade_date,external_deal_id,external_order_id,
                            symbol,side,occurred_at,quantity,price,fee,gross_amount,raw_payload_json)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (*key, external_order, symbol, side, occurred_at, quantity, price,
                         fee, gross, raw),
                    )
                    inserted += 1
                db.commit()
            except Exception:
                if db.in_transaction:
                    db.rollback()
                raise
        return {"inserted": inserted, "replayed": replayed}

    def list_fills(
        self, *, source: str, external_account_id: str, run_id: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["f.source=?", "f.external_account_id=?"]
        params: list[Any] = [source, external_account_id]
        if run_id is not None:
            clauses.append("m.run_id=?")
            params.append(run_id)
        with closing(self._connect()) as db:
            rows = db.execute(
                """SELECT f.*,m.run_id,m.internal_order_id,
                          m.context_digest AS run_context_digest,
                          m.run_context_json AS run_context_json,
                          o.code AS internal_symbol,o.side AS internal_side,
                          o.quantity AS internal_order_quantity,o.filled AS internal_filled_quantity,
                          o.status AS internal_order_status,
                          o.signal_at AS internal_order_signal_at
                   FROM strategy_run_external_fill_evidence f
                   LEFT JOIN strategy_run_external_order_mapping m
                     ON m.source=f.source
                    AND m.external_account_id=f.external_account_id
                    AND m.external_order_id=f.external_order_id
                   LEFT JOIN strategy_run_ledger_order o
                     ON o.run_id=m.run_id AND o.order_id=m.internal_order_id
                   WHERE """ + " AND ".join(clauses) +
                " ORDER BY f.occurred_at,f.external_deal_id", params,
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            raw = json.loads(item.pop("raw_payload_json"))
            item["raw_payload"] = raw
            item["run_context"] = json.loads(item.pop("run_context_json") or "{}")
            item["context_digest"] = item.pop("run_context_digest", "")
            item["mapped"] = bool(item.get("run_id") and item.get("internal_order_id"))
            result.append(item)
        return result


    def persist_reconciliations(
        self, *, results: Sequence[Mapping[str, Any]],
    ) -> dict[str, int]:
        inserted = replayed = 0
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                for result in results:
                    source = self._required_text(result, "source")
                    account = self._required_text(result, "external_account_id")
                    trade_date = self._required_text(result, "trade_date")
                    deal = self._required_text(result, "external_deal_id")
                    batch = self._required_text(result, "batch_id")
                    status = self._required_text(result, "status")
                    if status not in {"matched", "unmatched", "ambiguous", "variance"}:
                        raise StrategyRunExternalBrokerError("invalid reconciliation status")
                    payload = json.dumps(
                        dict(result), ensure_ascii=False, sort_keys=True,
                        separators=(",", ":"), allow_nan=False,
                    )
                    key = (source, account, trade_date, deal, batch)
                    evidence = db.execute(
                        """SELECT f.external_order_id,m.run_id,m.internal_order_id,m.context_digest,
                                  m.run_context_json,f.symbol,f.side,f.quantity,f.price,f.fee,
                                  f.gross_amount,f.occurred_at,o.code AS mapped_code,
                                  o.side AS mapped_side,o.quantity AS mapped_quantity,
                                  o.filled AS mapped_filled,o.signal_at AS mapped_signal_at
                           FROM strategy_run_external_fill_evidence f
                           LEFT JOIN strategy_run_external_order_mapping m
                             ON m.source=f.source
                            AND m.external_account_id=f.external_account_id
                            AND m.external_order_id=f.external_order_id
                           LEFT JOIN strategy_run_ledger_order o
                             ON o.run_id=m.run_id AND o.order_id=m.internal_order_id
                           WHERE f.source=? AND f.external_account_id=?
                             AND f.trade_date=? AND f.external_deal_id=?""",
                        (source, account, trade_date, deal),
                    ).fetchone()
                    if evidence is None:
                        raise StrategyRunExternalBrokerError("reconciliation references missing external deal evidence")
                    if (str(result.get("run_id") or "") != str(evidence["run_id"] or "")
                            or str(result.get("internal_order_id") or "") != str(evidence["internal_order_id"] or "")
                            or str(result.get("context_digest") or "") != str(evidence["context_digest"] or "")):
                        raise StrategyRunExternalBrokerError("reconciliation lineage does not match immutable broker mapping")
                    if str(evidence["context_digest"] or ""):
                        frozen_context = json.loads(evidence["run_context_json"] or "{}")
                        frozen_order = frozen_context.get("internal_order") or {}
                        if (str(frozen_order.get("order_id") or "") != str(evidence["internal_order_id"] or "")
                                or str(frozen_order.get("code") or "") != str(evidence["mapped_code"] or "")
                                or str(frozen_order.get("side") or "").upper() != str(evidence["mapped_side"] or "").upper()
                                or int(frozen_order.get("quantity") or 0) != int(evidence["mapped_quantity"] or 0)
                                or int(frozen_order.get("filled_quantity") or 0) > int(evidence["mapped_filled"] or 0)
                                or str(frozen_order.get("signal_at") or "") != str(evidence["mapped_signal_at"] or "")):
                            raise StrategyRunExternalBrokerError("mapped internal order no longer matches its frozen order attestation")
                    external_snapshot = ((result.get("comparison") or {}).get("external") or {})
                    if (str(external_snapshot.get("order_id") or "") != str(evidence["external_order_id"] or "")
                            or str(external_snapshot.get("symbol") or "") != str(evidence["symbol"])
                            or str(external_snapshot.get("side") or "").upper() != str(evidence["side"]).upper()
                            or int(external_snapshot.get("quantity") or 0) != int(evidence["quantity"])
                            or not math.isclose(float(external_snapshot.get("price") or 0), float(evidence["price"]), rel_tol=0, abs_tol=1e-12)
                            or (external_snapshot.get("fee") is None) != (evidence["fee"] is None)
                            or (evidence["fee"] is not None and not math.isclose(float(external_snapshot["fee"]), float(evidence["fee"]), rel_tol=0, abs_tol=1e-12))
                            or external_snapshot.get("gross_amount") != evidence["gross_amount"]
                            or str(external_snapshot.get("occurred_at") or "") != str(evidence["occurred_at"])):
                        raise StrategyRunExternalBrokerError("reconciliation external snapshot differs from immutable deal evidence")
                    if status == "matched":
                        if not result.get("internal_fill_id") or not result.get("run_id") or not result.get("internal_order_id"):
                            raise StrategyRunExternalBrokerError("matched reconciliation requires run/order/fill identity")
                        internal_fill = db.execute(
                            """SELECT order_id,code,side,price,quantity,fee,occurred_at
                               FROM strategy_run_ledger_fill
                               WHERE run_id=? AND fill_id=?""",
                            (result["run_id"], result["internal_fill_id"]),
                        ).fetchone()
                        if internal_fill is None or str(internal_fill[0]) != str(result["internal_order_id"]):
                            raise StrategyRunExternalBrokerError("matched internal fill does not belong to mapped V1 order")
                        matched_snapshot = ((result.get("comparison") or {}).get("matched_fill") or {})
                        if (str(matched_snapshot.get("fill_id") or "") != str(result["internal_fill_id"])
                                or str(matched_snapshot.get("symbol") or "") != str(internal_fill[1])
                                or str(matched_snapshot.get("side") or "").upper() != str(internal_fill[2]).upper()
                                or int(matched_snapshot.get("quantity") or 0) != int(internal_fill[4])
                                or not math.isclose(float(matched_snapshot.get("price") or 0), float(internal_fill[3]), rel_tol=0, abs_tol=1e-12)
                                or not math.isclose(float(matched_snapshot.get("fee") or 0), float(internal_fill[5]), rel_tol=0, abs_tol=1e-12)
                                or str(matched_snapshot.get("occurred_at") or "") != str(internal_fill[6])):
                            raise StrategyRunExternalBrokerError("matched internal fill changed after reconciliation calculation")
                    existing = db.execute(
                        """SELECT run_id,internal_order_id,internal_fill_id,status,
                                  blockers_json,comparison_json,context_digest
                           FROM strategy_run_external_reconciliation
                           WHERE source=? AND external_account_id=? AND trade_date=?
                             AND external_deal_id=? AND batch_id=?""", key,
                    ).fetchone()
                    values = (
                        result.get("run_id"), result.get("internal_order_id"),
                        result.get("internal_fill_id"), status,
                        json.dumps(result.get("blockers") or [], ensure_ascii=False),
                        payload, str(result.get("context_digest") or ""),
                    )
                    if existing is not None:
                        if tuple(existing) != values:
                            raise StrategyRunExternalBrokerError(
                                "reconciliation identity already exists with different result"
                            )
                        replayed += 1
                        continue
                    db.execute(
                        """INSERT INTO strategy_run_external_reconciliation
                           (source,external_account_id,trade_date,external_deal_id,batch_id,
                            run_id,internal_order_id,internal_fill_id,status,blockers_json,
                            comparison_json,context_digest)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (*key, *values),
                    )
                    inserted += 1
                db.commit()
            except Exception:
                if db.in_transaction:
                    db.rollback()
                raise
        return {"inserted": inserted, "replayed": replayed}

    def list_reconciliations(
        self, *, run_id: str | None = None, batch_id: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses, params = [], []
        if run_id is not None:
            clauses.append("run_id=?")
            params.append(run_id)
        if batch_id is not None:
            clauses.append("batch_id=?")
            params.append(batch_id)
        query = "SELECT * FROM strategy_run_external_reconciliation"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY created_at,external_deal_id"
        with closing(self._connect()) as db:
            rows = db.execute(query, params).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["blockers"] = json.loads(item.pop("blockers_json"))
            item["comparison"] = json.loads(item.pop("comparison_json"))
            result.append(item)
        return result

    def list_order_mappings(
        self, *, source: str, external_account_id: str, run_id: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["source=?", "external_account_id=?"]
        params: list[Any] = [source, external_account_id]
        if run_id is not None:
            clauses.append("run_id=?")
            params.append(run_id)
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM strategy_run_external_order_mapping WHERE "
                + " AND ".join(clauses) + " ORDER BY external_order_id", params,
            ).fetchall()
        return [dict(row) for row in rows]
