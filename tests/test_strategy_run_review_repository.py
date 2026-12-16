from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest

from stock_analysis import strategy_run_ledger
from infrastructure.repositories.strategy_run_review import StrategyRunReviewRepository
from infrastructure.repositories.strategy_run_external_broker import StrategyRunExternalBrokerRepository
from application.services.v1_strategy_run_review import V1StrategyRunReviewService


def _connect(path):
    def factory():
        db = sqlite3.connect(path, timeout=30)
        db.row_factory = sqlite3.Row
        return db
    return factory


def _context():
    payload = {
        "run": {"run_id": "run-review-1", "combination_id": "combo-1",
                "combination_version": 2},
        "strategy_refs": {
            kind: {"strategy_id": f"{kind}-1", "version": 1, "digest": f"{kind}-digest"}
            for kind in ("selection", "buy", "sell", "risk")
        },
        "selection_snapshot": {"run_id": "selection-1", "selected_count": 10},
        "internal_order": {"order_id": "order-1", "code": "110001",
                           "side": "BUY", "quantity": 100, "filled_quantity": 10,
                           "status": "partial", "signal_at": "2026-12-16T09:30:00+08:00"},
    }
    run_payload = {key: value for key, value in payload.items() if key != "internal_order"}
    canonical = json.dumps(run_payload, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), allow_nan=False)
    context_digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    order_canonical = json.dumps(
        {"context_digest": context_digest, "internal_order": payload["internal_order"]},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    )
    order_context_digest = hashlib.sha256(order_canonical.encode("utf-8")).hexdigest()
    return {
        **payload, "context_digest": context_digest,
        "order_context_digest": order_context_digest,
    }


class _ContextResolver:
    def resolve(self, *, run_id, internal_order_id):
        context = _context()
        assert context["run"]["run_id"] == run_id
        assert context["internal_order"]["order_id"] == internal_order_id
        return context

    def resolve_run(self, *, run_id):
        context = _context()
        assert context["run"]["run_id"] == run_id
        return {key: value for key, value in context.items()
                if key not in {"internal_order", "order_context_digest"}}


def _ready(tmp_path, monkeypatch):
    path = str(tmp_path / "v1-review.sqlite")
    connect = _connect(path)
    monkeypatch.setattr(strategy_run_ledger.store, "connect", connect)
    strategy_run_ledger.initialize_account("run-review-1", 100_000)
    with connect() as db:
        db.execute(
            """INSERT INTO strategy_run_ledger_order
               (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            ("run-review-1", "order-1", "110001", "BUY", "partial", 100, 10,
             "2026-12-16T09:30:00+08:00", "2026-12-16T09:35:00+08:00", "{}"),
        )
        db.execute(
            """INSERT INTO strategy_run_ledger_fill
               (run_id,fill_id,order_id,code,side,bar_end,price,quantity,fee,occurred_at,payload_json)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            ("run-review-1", "fill-1", "order-1", "110001", "BUY",
             "2026-12-16T09:35:00+08:00", 100, 10, 1,
             "2026-12-16T09:35:00+08:00", "{}"),
        )
    external = StrategyRunExternalBrokerRepository(connect)
    context = _context()
    external.create_order_mapping({
        "source": "eastmoney", "external_account_id": "broker-account-1",
        "external_order_id": "broker-order-1", "run_id": "run-review-1",
        "internal_order_id": "order-1", "run_context": context,
    })
    external.persist_fills(
        source="eastmoney", external_account_id="broker-account-1",
        candidates=[{
            "external_deal_id": "deal-1", "trade_date": "2026-12-16",
            "external_order_id": "broker-order-1", "symbol": "110001",
            "side": "BUY", "occurred_at": "2026-12-16T09:35:00+08:00",
            "quantity": 10, "price": 100, "fee": 1, "gross_amount": 1000,
            "normalization_contract": "v1-broker-fill/1",
            "quantity_unit": "bonds", "price_unit": "CNY_per_bond",
            "fee_unit": "CNY", "gross_amount_basis": "price_times_quantity",
        }],
    )
    external.persist_reconciliations(results=[{
        "source": "eastmoney", "external_account_id": "broker-account-1",
        "trade_date": "2026-12-16", "external_deal_id": "deal-1",
        "batch_id": "broker-batch-1", "run_id": "run-review-1",
        "internal_order_id": "order-1", "internal_fill_id": "fill-1",
        "status": "matched", "blockers": [], "context_digest": context["context_digest"],
        "comparison": {
            "external": {
                "order_id": "broker-order-1", "symbol": "110001", "side": "BUY",
                "quantity": 10, "price": 100, "fee": 1, "gross_amount": 1000,
                "occurred_at": "2026-12-16T09:35:00+08:00",
            },
            "matched_fill": {
                "fill_id": "fill-1", "symbol": "110001", "side": "BUY",
                "quantity": 10, "price": 100, "fee": 1,
                "occurred_at": "2026-12-16T09:35:00+08:00",
            },
        },
    }])
    return connect, StrategyRunReviewRepository(connect), external


def test_v1_run_review_is_persisted_versioned_and_idempotent(tmp_path, monkeypatch):
    connect, repository, external = _ready(tmp_path, monkeypatch)
    service = V1StrategyRunReviewService(
        review_repository=repository,
        internal_fill_reader=strategy_run_ledger.list_fills,
        reconciliation_reader=lambda run_id, batch_id: external.list_reconciliations(
            run_id=run_id, batch_id=batch_id,
        ),
        context_resolver=_ContextResolver(),
    )
    first = service.persist_review(
        run_context=_context(),
        report={"summary": {"trades": 1, "pnl": 12.5}, "metrics_version": "review/1"},
        reconciliation_batch_id="broker-batch-1",
    )
    replay = service.persist_review(
        run_context=_context(),
        report={"summary": {"trades": 1, "pnl": 12.5}, "metrics_version": "review/1"},
        reconciliation_batch_id="broker-batch-1",
    )
    assert first["review_id"] == replay["review_id"]
    assert first["revision"] == 1
    assert replay["idempotent_replay"] is True
    assert first["source_fill_ids"] == ["fill-1"]
    assert first["report"]["provenance"]["reconciliation_batch_id"] == "broker-batch-1"
    assert first["report"]["external_broker_reconciliation"]["results"][0]["internal_fill_id"] == "fill-1"

    second = service.persist_review(
        run_context=_context(),
        report={"summary": {"trades": 1, "pnl": 10.0}, "metrics_version": "review/1"},
        reconciliation_batch_id="broker-batch-1",
    )
    assert second["revision"] == 2
    assert second["review_id"] != first["review_id"]
    assert [item["revision"] for item in repository.list_reports("run-review-1")] == [1, 2]

    with connect() as db:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute(
                "UPDATE strategy_run_review_report SET report_json='{}' WHERE review_id=?",
                (first["review_id"],),
            )
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute(
                "DELETE FROM strategy_run_review_report WHERE review_id=?",
                (first["review_id"],),
            )


def test_v1_run_review_can_persist_even_when_run_has_no_orders_or_fills(tmp_path, monkeypatch):
    path = str(tmp_path / "v1-review-empty.sqlite")
    connect = _connect(path)
    monkeypatch.setattr(strategy_run_ledger.store, "connect", connect)
    strategy_run_ledger.initialize_account("run-review-1", 100_000)
    repository = StrategyRunReviewRepository(connect)
    service = V1StrategyRunReviewService(
        review_repository=repository,
        internal_fill_reader=lambda run_id: [],
        context_resolver=_ContextResolver(),
    )
    run_context = _ContextResolver().resolve_run(run_id="run-review-1")
    result = service.persist_review(
        run_context=run_context,
        report={"summary": {"trades": 0, "pnl": 0}},
        source_fill_ids=[],
    )
    assert result["revision"] == 1
    assert result["source_fill_ids"] == []
    assert result["run_context"].get("internal_order") is None


def test_v1_review_rejects_fill_ids_outside_the_run(tmp_path, monkeypatch):
    _, repository, external = _ready(tmp_path, monkeypatch)
    service = V1StrategyRunReviewService(
        review_repository=repository,
        internal_fill_reader=strategy_run_ledger.list_fills,
        reconciliation_reader=lambda run_id, batch_id: external.list_reconciliations(
            run_id=run_id, batch_id=batch_id,
        ),
        context_resolver=_ContextResolver(),
    )
    with pytest.raises(ValueError, match="outside"):
        service.persist_review(
            run_context=_context(), report={"summary": {}},
            source_fill_ids=["not-in-run"],
        )
