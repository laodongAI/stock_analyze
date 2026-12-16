from __future__ import annotations

import json
import sqlite3

import pytest

from stock_analysis import strategy_run_ledger
from infrastructure.repositories.strategy_run_external_broker import (
    StrategyRunExternalBrokerError,
    StrategyRunExternalBrokerRepository,
)


def _connection_factory(path):
    def connect():
        db = sqlite3.connect(path, timeout=30)
        db.row_factory = sqlite3.Row
        return db
    return connect


def _ready_repository(tmp_path, monkeypatch):
    path = str(tmp_path / "v1-run-ledger.sqlite")
    connect = _connection_factory(path)
    monkeypatch.setattr(strategy_run_ledger.store, "connect", connect)
    strategy_run_ledger.initialize_account("run-v1-1", 100_000, 8)
    with connect() as db:
        db.execute(
            """INSERT INTO strategy_run_ledger_order
               (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            ("run-v1-1", "internal-order-1", "123001", "BUY", "pending",
             100, 0, "2026-12-15T09:30:00", "2026-12-15T09:30:00", "{}"),
        )
    return connect, StrategyRunExternalBrokerRepository(connect)


def _candidate(**changes):
    row = {
        "external_deal_id": "deal-001",
        "trade_date": "2026-12-15",
        "external_order_id": "broker-order-001",
        "symbol": "123001",
        "side": "BUY",
        "occurred_at": "2026-12-15T09:35:00+08:00",
        "quantity": 10,
        "price": 100.25,
        "fee": 0.12,
        "gross_amount": 1002.5,
        "broker_sequence": "seq-1",
        "normalization_contract": "v1-broker-fill/1",
        "gross_amount_basis": "price_times_quantity",
        "quantity_unit": "bonds",
        "price_unit": "CNY_per_bond",
        "fee_unit": "CNY",
    }
    row.update(changes)
    return row


def test_v1_external_order_mapping_is_run_scoped_immutable_and_idempotent(tmp_path, monkeypatch):
    _, repo = _ready_repository(tmp_path, monkeypatch)
    mapping = {
        "source": "eastmoney",
        "external_account_id": "broker-account-1",
        "external_order_id": "broker-order-001",
        "run_id": "run-v1-1",
        "internal_order_id": "internal-order-1",
    }
    first = repo.create_order_mapping(mapping)
    replay = repo.create_order_mapping(mapping)
    assert first == replay
    listed = repo.list_order_mappings(
        source="eastmoney", external_account_id="broker-account-1",
        run_id="run-v1-1",
    )
    assert len(listed) == 1
    assert {key: listed[0][key] for key in mapping} == mapping

    with pytest.raises(StrategyRunExternalBrokerError, match="immutable"):
        repo.create_order_mapping({**mapping, "internal_order_id": "another-order"})

    with pytest.raises(StrategyRunExternalBrokerError, match="does not exist"):
        repo.create_order_mapping({**mapping, "external_order_id": "unknown",
                                   "internal_order_id": "missing-order"})


def test_v1_external_fill_evidence_is_idempotent_and_late_mapping_links_without_mutation(
    tmp_path, monkeypatch,
):
    _, repo = _ready_repository(tmp_path, monkeypatch)
    candidate = _candidate()
    assert repo.persist_fills(
        source="eastmoney", external_account_id="broker-account-1",
        candidates=[candidate],
    ) == {"inserted": 1, "replayed": 0}
    assert repo.persist_fills(
        source="eastmoney", external_account_id="broker-account-1",
        candidates=[candidate],
    ) == {"inserted": 0, "replayed": 1}

    unlinked = repo.list_fills(source="eastmoney", external_account_id="broker-account-1")
    assert len(unlinked) == 1
    assert unlinked[0]["mapped"] is False
    raw_before = unlinked[0]["raw_payload"]

    repo.create_order_mapping({
        "source": "eastmoney",
        "external_account_id": "broker-account-1",
        "external_order_id": "broker-order-001",
        "run_id": "run-v1-1",
        "internal_order_id": "internal-order-1",
    })
    linked = repo.list_fills(
        source="eastmoney", external_account_id="broker-account-1",
        run_id="run-v1-1",
    )
    assert len(linked) == 1
    assert linked[0]["mapped"] is True
    assert linked[0]["internal_order_id"] == "internal-order-1"
    assert linked[0]["internal_symbol"] == "123001"
    assert linked[0]["internal_side"] == "BUY"
    assert linked[0]["internal_order_quantity"] == 100
    assert linked[0]["internal_filled_quantity"] == 0
    assert linked[0]["raw_payload"] == raw_before

    with pytest.raises(StrategyRunExternalBrokerError, match="different raw payload"):
        repo.persist_fills(
            source="eastmoney", external_account_id="broker-account-1",
            candidates=[_candidate(price=100.30)],
        )


def test_v1_external_evidence_is_append_only_and_never_creates_paper_fills(tmp_path, monkeypatch):
    connect, repo = _ready_repository(tmp_path, monkeypatch)
    mapping = {
        "source": "eastmoney", "external_account_id": "broker-account-1",
        "external_order_id": "broker-order-001", "run_id": "run-v1-1",
        "internal_order_id": "internal-order-1",
    }
    repo.create_order_mapping(mapping)
    repo.persist_fills(
        source="eastmoney", external_account_id="broker-account-1",
        candidates=[_candidate()],
    )

    with connect() as db:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute(
                """UPDATE strategy_run_external_order_mapping
                   SET internal_order_id='changed'"""
            )
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute(
                """DELETE FROM strategy_run_external_fill_evidence
                   WHERE external_deal_id='deal-001'"""
            )
        assert db.execute(
            "SELECT COUNT(*) FROM strategy_run_ledger_fill"
        ).fetchone()[0] == 0
        assert db.execute(
            "SELECT COUNT(*) FROM strategy_run_external_fill_evidence"
        ).fetchone()[0] == 1


def test_v1_external_fill_batch_rolls_back_on_conflicting_duplicate(tmp_path, monkeypatch):
    _, repo = _ready_repository(tmp_path, monkeypatch)
    with pytest.raises(StrategyRunExternalBrokerError, match="different raw payload"):
        repo.persist_fills(
            source="eastmoney", external_account_id="broker-account-1",
            candidates=[_candidate(), _candidate(price=101)],
        )
    assert repo.list_fills(
        source="eastmoney", external_account_id="broker-account-1",
    ) == []


def _persist_external_deal_process(database_path, queue):
    try:
        repository = StrategyRunExternalBrokerRepository(
            _connection_factory(database_path)
        )
        result = repository.persist_fills(
            source="eastmoney", external_account_id="broker-account-1",
            candidates=[_candidate()],
        )
        queue.put(("ok", result))
    except Exception as exc:
        queue.put(("error", type(exc).__name__, str(exc)))


def test_v1_external_deal_duplicate_import_is_serialized_across_processes(tmp_path):
    import multiprocessing

    database_path = str(tmp_path / "v1-broker-process-race.sqlite")
    context = multiprocessing.get_context("spawn")
    queue = context.Queue()
    workers = [
        context.Process(
            target=_persist_external_deal_process,
            args=(database_path, queue),
        )
        for _ in range(2)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
        assert not worker.is_alive(), "broker evidence import process timed out"
        assert worker.exitcode == 0
    outcomes = [queue.get(timeout=5) for _ in workers]
    assert all(item[0] == "ok" for item in outcomes), outcomes
    assert sorted(item[1]["inserted"] for item in outcomes) == [0, 1]
    assert sorted(item[1]["replayed"] for item in outcomes) == [0, 1]

    repository = StrategyRunExternalBrokerRepository(
        _connection_factory(database_path)
    )
    rows = repository.list_fills(
        source="eastmoney", external_account_id="broker-account-1",
    )
    assert len(rows) == 1


def _mapped_context():
    import hashlib

    payload = {
        "run": {"run_id": "run-v1-1", "combination_id": "combo.v1",
                "combination_version": 1},
        "strategy_refs": {
            kind: {"strategy_id": f"{kind}.v1", "version": 1, "digest": f"{kind}-digest"}
            for kind in ("selection", "buy", "sell", "risk")
        },
        "selection_snapshot": {"run_id": "selection-1", "selected_count": 10},
        "internal_order": {"order_id": "internal-order-1", "code": "123001",
                           "side": "BUY", "quantity": 100, "filled_quantity": 0,
                           "status": "pending", "signal_at": "2026-12-15T09:30:00"},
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


def _insert_internal_fill(connect, *, fill_id="internal-fill-1", price=100.25,
                          fee=0.12, occurred_at="2026-12-15T09:35:00+08:00"):
    with connect() as db:
        db.execute(
            """INSERT INTO strategy_run_ledger_fill
               (run_id,fill_id,order_id,code,side,bar_end,price,quantity,fee,occurred_at,payload_json)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            ("run-v1-1", fill_id, "internal-order-1", "123001", "BUY",
             occurred_at, price, 10, fee, occurred_at, "{}"),
        )
        db.execute(
            """UPDATE strategy_run_ledger_order SET filled=filled+10,status='partially_filled'
               WHERE run_id='run-v1-1' AND order_id='internal-order-1'"""
        )


def test_v1_order_mapping_freezes_resolved_run_context(tmp_path, monkeypatch):
    _, repo = _ready_repository(tmp_path, monkeypatch)
    mapping = {
        "source": "eastmoney", "external_account_id": "broker-account-1",
        "external_order_id": "broker-order-001", "run_id": "run-v1-1",
        "internal_order_id": "internal-order-1", "run_context": _mapped_context(),
    }
    first = repo.create_order_mapping(mapping)
    replay = repo.create_order_mapping(mapping)
    assert first == replay
    assert first["context_digest"] == _mapped_context()["context_digest"]
    assert json.loads(first["run_context_json"]) == _mapped_context()
    with pytest.raises(StrategyRunExternalBrokerError, match="immutable"):
        repo.create_order_mapping({**mapping, "run_context": {
            **_mapped_context(), "context_digest": "b" * 64,
        }})


def test_v1_external_deal_reconciles_to_one_exact_internal_fill(tmp_path, monkeypatch):
    from application.services.v1_external_broker_reconciliation import (
        V1ExternalBrokerReconciliationService,
    )

    connect, repo = _ready_repository(tmp_path, monkeypatch)
    repo.create_order_mapping({
        "source": "eastmoney", "external_account_id": "broker-account-1",
        "external_order_id": "broker-order-001", "run_id": "run-v1-1",
        "internal_order_id": "internal-order-1", "run_context": _mapped_context(),
    })
    _insert_internal_fill(connect)
    repo.persist_fills(
        source="eastmoney", external_account_id="broker-account-1",
        candidates=[_candidate()],
    )
    service = V1ExternalBrokerReconciliationService(
        evidence_repository=repo,
        internal_fill_reader=lambda run_id: strategy_run_ledger.list_fills(run_id),
    )
    result = service.reconcile_run(
        run_id="run-v1-1", source="eastmoney",
        external_account_id="broker-account-1", batch_id="batch-1",
    )
    assert result["counts"] == {
        "matched": 1, "unmatched": 0, "ambiguous": 0, "variance": 0,
    }
    assert result["results"][0]["internal_fill_id"] == "internal-fill-1"
    assert result["results"][0]["context_digest"] == _mapped_context()["context_digest"]
    replay = service.reconcile_run(
        run_id="run-v1-1", source="eastmoney",
        external_account_id="broker-account-1", batch_id="batch-1",
    )
    assert replay["replayed"] is True
    assert replay["results"][0]["internal_fill_id"] == "internal-fill-1"


def test_v1_external_deal_reconciliation_rejects_ambiguous_internal_fill_candidates(
    tmp_path, monkeypatch,
):
    from application.services.v1_external_broker_reconciliation import (
        V1ExternalBrokerReconciliationService,
    )

    connect, repo = _ready_repository(tmp_path, monkeypatch)
    repo.create_order_mapping({
        "source": "eastmoney", "external_account_id": "broker-account-1",
        "external_order_id": "broker-order-001", "run_id": "run-v1-1",
        "internal_order_id": "internal-order-1", "run_context": _mapped_context(),
    })
    _insert_internal_fill(connect, fill_id="internal-fill-1")
    _insert_internal_fill(connect, fill_id="internal-fill-2")
    repo.persist_fills(
        source="eastmoney", external_account_id="broker-account-1",
        candidates=[_candidate()],
    )
    service = V1ExternalBrokerReconciliationService(
        evidence_repository=repo,
        internal_fill_reader=lambda run_id: strategy_run_ledger.list_fills(run_id),
    )
    result = service.reconcile_run(
        run_id="run-v1-1", source="eastmoney",
        external_account_id="broker-account-1", batch_id="batch-ambiguous",
    )
    assert result["counts"]["ambiguous"] == 1
    assert result["results"][0]["internal_fill_id"] is None
    assert "MULTIPLE_EXACT_INTERNAL_FILL_CANDIDATES" in result["results"][0]["blockers"]


def test_v1_external_deal_reconciliation_reports_fee_or_price_variance(
    tmp_path, monkeypatch,
):
    from application.services.v1_external_broker_reconciliation import (
        V1ExternalBrokerReconciliationService,
    )

    connect, repo = _ready_repository(tmp_path, monkeypatch)
    repo.create_order_mapping({
        "source": "eastmoney", "external_account_id": "broker-account-1",
        "external_order_id": "broker-order-001", "run_id": "run-v1-1",
        "internal_order_id": "internal-order-1", "run_context": _mapped_context(),
    })
    _insert_internal_fill(connect, fee=0.80)
    repo.persist_fills(
        source="eastmoney", external_account_id="broker-account-1",
        candidates=[_candidate()],
    )
    service = V1ExternalBrokerReconciliationService(
        evidence_repository=repo,
        internal_fill_reader=lambda run_id: strategy_run_ledger.list_fills(run_id),
    )
    result = service.reconcile_run(
        run_id="run-v1-1", source="eastmoney",
        external_account_id="broker-account-1", batch_id="batch-variance",
    )
    assert result["counts"]["variance"] == 1
    assert result["results"][0]["internal_fill_id"] is None
    assert "NO_EXACT_INTERNAL_FILL_MATCH" in result["results"][0]["blockers"]
